"""Tasks as data, and what whoever enqueues or operates the queue can do with them."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, ClassVar

import bson
from bson import ObjectId
from odeem import (
    Attr,
    CreatedAt,
    Embedded,
    Generated,
    Id,
    Index,
    Model,
    OdeemContext,
    default,
)
from odeem.codec import decode, encode, same_bson, utc_ms
from odeem.context import CODEC, Document, Scope, operation
from pymongo import ReadPreference
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.errors import DuplicateKeyError
from pymongo.write_concern import WriteConcern

from .errors import InvalidTaskError, TaskConflictError
from .indexes import require_key_index

COLLECTION = "odeem_tasks"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
"""Any date is later: comparing with it leaves out what is missing or null."""

ACTIVE: Document = {"$gte": EPOCH}
"""Condition of `due` for a task that has not finished."""

MAX_DATA = 1_000_000
MAX_KEY = 512
_CLASHES = 20


class TaskRecord(Model, collection=COLLECTION):
    """A task as it is stored. It can be queried even if the class of the task is not imported.

    The worker writes these fields: change them only with `cancel()` and `retry()`.
    """

    id: Attr[Annotated[Id, Generated()]]
    kind: Attr[str]
    data: Attr[dict[str, Any]]
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    due: Attr[datetime | None] = default(None)
    """When it can be taken. While it runs, until when it belongs to its worker."""
    attempt: Attr[int] = default(0)
    """How many times it has been taken."""
    token: Attr[str | None] = default(None)
    """The run that owns it."""
    key: Attr[str | None] = default(None)
    error: Attr[str | None] = default(None)
    """Class of the last error."""
    failed: Attr[datetime | None] = default(None)
    """When it ran out of attempts."""
    expires: Attr[datetime | None] = default(None)
    """When MongoDB may delete it. Only a finished task has it."""
    scheduled: Attr[datetime | None] = default(None)
    """The occurrence it is for, if a schedule enqueued it."""

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        active_key = cls.key.gt("") & cls.due.gte(EPOCH)
        return (
            Index(cls.kind.asc(), cls.due.asc()),
            Index(cls.kind.asc(), cls.key.asc(), name="active_key", unique=True, where=active_key),
            Index(cls.expires.asc(), expire_after=timedelta(0)),
        )


@dataclass(frozen=True, slots=True)
class Enqueued:
    """Answer of `Task.enqueue()`."""

    id: ObjectId
    """Identity of the task, which may be one that was already there."""
    created: bool
    """Whether this call added it."""


class Task(Embedded):
    """Base of the tasks: a subclass declares its data, and its `kind=`, which is what is stored.

    What runs it is registered apart, with `Worker.handles()`.
    """

    __odeem_task__: ClassVar[str | None] = None

    def __init_subclass__(cls, *, kind: str | None = None, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if kind is not None and not (isinstance(kind, str) and 0 < len(kind) <= 100):
            raise InvalidTaskError(f"{cls.__name__}: kind= must be a text of 1 to 100 characters")
        cls.__odeem_task__ = kind

    async def enqueue(
        self,
        *,
        key: str | None = None,
        at: datetime | None = None,
        after: timedelta | None = None,
        id: ObjectId | None = None,
        using: OdeemContext | None = None,
    ) -> Enqueued:
        """Store the task, in the active transaction if there is one.

        `at` or `after` delay it. While a task of this kind with the same `key` has not finished,
        no other is added. With `id`, a call whose answer was lost can be repeated.
        """
        kind = kind_of(type(self))
        now = utc_ms(datetime.now(UTC))
        document = new_document(kind, checked_data(self), now, _due(now, at, after), id)
        if key is not None:
            if not isinstance(key, str) or not 0 < len(key.encode()) <= MAX_KEY:
                raise InvalidTaskError(f"{kind}: key= must be a text of 1 to {MAX_KEY} bytes")
            document["key"] = key
        async with operation(using) as scope:
            if key is not None:
                await require_key_index(scope.context)
            if key is None and id is None:
                await durable(scope).insert_one(document, session=scope.session)
                return Enqueued(document["_id"], True)
            return await _enqueue_once(scope, document)


def new_document(
    kind: str, data: Document, now: datetime, due: datetime, id: ObjectId | None = None
) -> Document:
    return {
        "_id": ObjectId() if id is None else id,
        "kind": kind,
        "data": data,
        "created_at": now,
        "due": due,
        "attempt": 0,
    }


async def _enqueue_once(scope: Scope, document: Document) -> Enqueued:
    kind, key, identity = document["kind"], document.get("key"), document["_id"]
    collection = durable(scope)
    if key is None:
        same: Document = {"_id": identity}
    else:
        same = {"kind": kind, "key": key, "due": ACTIVE}
    # MongoDB takes the values of an equality from the filter.
    insert = {k: v for k, v in document.items() if k not in same or k == "due"}
    for clash in range(_CLASHES):
        try:
            # The document as it was: there is none if this call added it.
            found = await collection.find_one_and_update(
                same, {"$setOnInsert": insert}, upsert=True, session=scope.session
            )
        except DuplicateKeyError as error:
            pattern = (error.details or {}).get("keyPattern", {})
            ours = pattern in ({"_id": 1}, {"kind": 1, "key": 1})
            if scope.session is not None or not ours or clash == _CLASHES - 1:
                raise
            if "_id" not in pattern:
                continue  # Another call added the key at once, or its task has just finished.
            found = await collection.find_one({"_id": identity})
            if found is None:
                continue
        if found is None:
            return Enqueued(identity, True)
        if found["_id"] == identity and not (
            found["kind"] == kind
            and found.get("key") == key
            and same_bson(found["data"], document["data"])
        ):
            raise TaskConflictError(f"{kind}: another task has the identity {identity}")
        return Enqueued(found["_id"], False)
    raise AssertionError("unreachable")


def checked_data(task: Task) -> Document:
    data: Document = encode(task)
    load_task(type(task), data)  # It may have changed since it was validated.
    if len(bson.encode(data, codec_options=CODEC)) > MAX_DATA:
        raise InvalidTaskError(
            f"{type(task).__name__}: over {MAX_DATA} bytes; store the data apart and refer to it"
        )
    return data


def _due(now: datetime, at: datetime | None, after: timedelta | None) -> datetime:
    if at is not None and after is not None:
        raise InvalidTaskError("Pass at= or after=, not both")
    if at is not None:
        if at.tzinfo is None:
            raise InvalidTaskError("at= needs a time zone")
        if at < EPOCH:
            raise InvalidTaskError("at= is before 1970")
        return utc_ms(at)
    if after is not None:
        if after < timedelta(0):
            raise InvalidTaskError("after= cannot be negative")
        return utc_ms(now + after)
    return now


def kind_of(task: type[Task]) -> str:
    if task.__odeem_task__ is None:
        raise InvalidTaskError(f"{task.__name__} has no kind; pass kind= in its declaration")
    return task.__odeem_task__


def load_task[T: Task](task: type[T], data: Any) -> T:
    if not isinstance(data, dict):
        raise InvalidTaskError(f"{task.__name__}: the stored data is not a document")
    # `decode()` gives the names of the fields. An alias is for data from outside.
    return task.model_validate(decode(task, data), by_alias=False, by_name=True)


def durable(scope: Scope, name: str = COLLECTION) -> AsyncCollection[Document]:
    """A collection of the package, read from the primary and written with `majority`.

    A transaction takes both from its commit instead.
    """
    collection = scope.collection(name)
    if scope.session is not None:
        return collection
    return collection.with_options(
        read_preference=ReadPreference.PRIMARY, write_concern=WriteConcern("majority")
    )


async def cancel(id: ObjectId, *, using: OdeemContext | None = None) -> bool:
    """Remove a task that has not finished, and return whether it did.

    It undoes nothing: a handler that is running finds out later, and may have done part of it.
    """
    async with operation(using) as scope:
        result = await durable(scope).delete_one({"_id": id, "due": ACTIVE}, session=scope.session)
    return result.deleted_count == 1


async def retry(id: ObjectId, *, using: OdeemContext | None = None) -> bool:
    """Put a failed task back with all its attempts, and return whether there was one."""
    async with operation(using) as scope:
        try:
            result = await durable(scope).update_one(
                {"_id": id, "failed": {"$gte": EPOCH}},
                [{"$set": {"due": "$$NOW", "attempt": 0}}, {"$unset": ["failed", "error"]}],
                session=scope.session,
            )
        except DuplicateKeyError:
            # Without the cause, whose message has the key.
            raise TaskConflictError(f"An active task has the key of {id}") from None
    return result.matched_count == 1


@dataclass(frozen=True, slots=True)
class TaskCounts:
    """Tasks of a kind that have not finished well."""

    waiting: int
    running: int
    abandoned: int
    """Taken by a worker that stopped renewing. The next one that handles the kind takes them."""
    failed: int
    oldest_due: datetime | None
    """The earliest `due`. Far in the past, no worker handles the kind or they cannot keep up."""


async def task_counts(*, using: OdeemContext | None = None) -> dict[str, TaskCounts]:
    """Count the tasks by kind, also of those that no worker handles. It reads all of them."""

    def total(condition: Any) -> Document:
        return {"$sum": {"$cond": [condition, 1, 0]}}

    active = {"$gte": ["$due", EPOCH]}
    owned = {"$gt": ["$token", None]}
    ours = {"$gt": ["$due", "$$NOW"]}
    pipeline: list[Document] = [
        {"$match": {"$or": [{"due": ACTIVE}, {"failed": {"$gte": EPOCH}}]}},
        {
            "$group": {
                "_id": "$kind",
                "waiting": total({"$and": [active, {"$not": [owned]}]}),
                "running": total({"$and": [active, owned, ours]}),
                "abandoned": total({"$and": [active, owned, {"$not": [ours]}]}),
                "failed": total({"$not": [active]}),
                "oldest_due": {"$min": "$due"},
            }
        },
        {"$sort": {"_id": 1}},
    ]
    async with operation(using) as scope:
        cursor = await durable(scope).aggregate(pipeline, session=scope.session)
        rows = await cursor.to_list()
    return {row.pop("_id"): TaskCounts(**row) for row in rows}
