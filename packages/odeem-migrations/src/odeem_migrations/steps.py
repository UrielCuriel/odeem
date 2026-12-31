"""The changes a migration is made of. Building one performs no IO."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field as attribute  # Some steps have their own `field`.
from typing import Any

from bson import encode
from bson.raw_bson import RawBSONDocument
from odeem.context import CODEC, Document, Scope
from pymongo import ReadPreference, UpdateOne
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.write_concern import WriteConcern

from .errors import (
    IndexConflictError,
    InvalidMigrationError,
    MigrationLockedError,
    StillPendingError,
)

HISTORY = "odeem_migrations"
LOCK = "odeem_migrations_lock"
ENVIRONMENT = "odeem_migrations_environment"
SEEDS = "odeem_migrations_seeds"
RESERVED = frozenset({HISTORY, LOCK, ENVIRONMENT, SEEDS})
_MAX_PASSES = 10


@dataclass(slots=True)
class Lease:
    """The lock while this process has it. Each one that is taken has a higher `token`."""

    owner: str
    token: int
    expires: float
    """In the clock of the event loop."""


LEASE: ContextVar[Lease | None] = ContextVar("odeem_migrations_lease", default=None)


def lock_lost() -> MigrationLockedError:
    return MigrationLockedError(
        "The lock was lost, so the migration stopped; run it again to continue"
    )


def check_lease() -> None:
    """Fail if the lock may be of another process by now.

    A function that blocks the event loop also stops the renewal, which could not say it.
    """
    lease = LEASE.get()
    if lease is not None and asyncio.get_running_loop().time() >= lease.expires:
        raise lock_lost()


def durable(scope: Scope, name: str) -> AsyncCollection[Document]:
    """Collection that reads from the primary and whose writes survive a failover.

    Otherwise a migration could be recorded as finished without what it wrote.
    """
    check_lease()
    return scope.collection(name).with_options(
        read_preference=ReadPreference.PRIMARY, write_concern=WriteConcern("majority")
    )


class _Todo:
    """What a draft leaves for a person to decide. See `TODO`."""

    def __repr__(self) -> str:
        return "TODO"


TODO: Any = _Todo()
"""Placeholder of a draft. A migration that still has it does not load."""


class Step(ABC):
    """One change to the database. Running it again when nothing is pending does nothing."""

    __slots__ = ()
    destructive: bool = False
    """It may remove something that cannot be recovered, so it needs confirmation.

    It is not in the signature, because it does not change what the step does.
    """

    def __str__(self) -> str:
        return f"{type(self).__name__}({getattr(self, 'collection', '')!r})"

    def inverse(self) -> Step | None:
        """The step that undoes this one, if it can be known without asking its author."""
        return None

    @abstractmethod
    def signature(self) -> Document:
        """What identifies the step, to notice that a finished migration was edited."""

    @abstractmethod
    async def count(self, scope: Scope) -> int:
        """How many documents or indexes are pending now. Only reads."""

    @abstractmethod
    async def run(self, scope: Scope) -> int:
        """Change what is pending and return how many documents or indexes changed."""


@dataclass(frozen=True, slots=True)
class Update(Step):
    """Computes fields inside MongoDB, without bringing the documents to Python.

    `pending` is a MongoDB filter, and `set` gives an aggregation expression for each field. Once
    set, a document must no longer match `pending`; this is checked before writing anything.

    Here and in the other steps, `revision` names the field of `Revision()`, to raise it. Then a
    `save()` of what was read before the change fails instead of overwriting it.

    With `destructive=True`, for example if it overwrites a value that is not kept anywhere, it
    needs confirmation.
    """

    collection: str
    pending: Mapping[str, Any]
    set: Mapping[str, Any]
    revision: str | None = None
    destructive: bool = attribute(default=False, kw_only=True)

    def __post_init__(self) -> None:
        _check_collection(self, self.collection)
        _check_pending(self, self.pending)
        if not self.set or any(name.startswith("$") for name in self.set):
            raise InvalidMigrationError(f"{self}: `set` needs field names and their expressions")
        _check_todo(self, self.set)
        _check_revision(self, self.revision, self.set)
        if _mentions(self.set, "$$REMOVE"):
            raise InvalidMigrationError(f"{self}: use DropField to remove a field")

    def signature(self) -> Document:
        return {
            "kind": "update",
            "collection": self.collection,
            "pending": self.pending,
            "set": self.set,
            "revision": self.revision,
        }

    async def count(self, scope: Scope) -> int:
        return await scope.collection(self.collection).count_documents(self.pending)

    async def run(self, scope: Scope) -> int:
        collection = durable(scope, self.collection)
        change = {"$set": dict(self.set)}
        if self.revision:
            now = {"$ifNull": [f"${self.revision}", 0]}
            change["$set"][self.revision] = {"$add": [now, 1]}
        if await _any(collection, [{"$match": self.pending}, change, {"$match": self.pending}]):
            raise StillPendingError(
                f"{self}: some documents would still match `pending` after the change; nothing "
                "was written"
            )
        return (await collection.update_many(self.pending, [change])).modified_count


@dataclass(frozen=True, slots=True)
class Transform(Step):
    """Computes fields with a Python function, for what an aggregation cannot express.

    `apply` receives the `_id` and the declared `fields` of a document, and returns the ones to
    set. It cannot see or write any other. If one of them changes in the meantime, the document is
    read and computed again instead of being overwritten. `destructive` is as in `Update`.
    """

    collection: str
    pending: Mapping[str, Any]
    fields: Sequence[str]
    apply: Callable[[Document], Mapping[str, Any]]
    batch: int = 1000
    revision: str | None = None
    destructive: bool = attribute(default=False, kw_only=True)

    def __post_init__(self) -> None:
        _check_collection(self, self.collection)
        _check_pending(self, self.pending)
        if isinstance(self.fields, str) or not self.fields:
            raise InvalidMigrationError(f"{self}: `fields` is a list of field names")
        for name in self.fields:
            _check_field(self, name)
            if "." in name:
                raise InvalidMigrationError(f"{self}: declare the whole {name.split('.')[0]!r}")
        _check_revision(self, self.revision, self.fields)
        if self.batch < 1:
            raise InvalidMigrationError(f"{self}: `batch` must be positive")

    def signature(self) -> Document:
        return {
            "kind": "transform",
            "collection": self.collection,
            "pending": self.pending,
            "fields": list(self.fields),
            "apply": _name(self.apply),
            "revision": self.revision,
        }

    async def count(self, scope: Scope) -> int:
        return await scope.collection(self.collection).count_documents(self.pending)

    async def run(self, scope: Scope) -> int:
        collection = durable(scope, self.collection)
        changed = 0
        for _ in range(_MAX_PASSES):
            done, skipped = await self._pass(collection, probe=not changed)
            changed += done
            if not skipped:
                return changed
        raise StillPendingError(f"{self}: other writes keep changing the pending documents")

    async def _pass(self, collection: AsyncCollection[Document], probe: bool) -> tuple[int, int]:
        """Go once over what is pending. Return how many changed, and how many someone else did."""
        # An inclusion projection keeps the size of what travels independent of the document.
        projection = dict.fromkeys(self.fields, 1)
        current = {name: f"${name}" for name in self.fields}
        done = skipped = 0
        async with collection.find(self.pending, projection, batch_size=self.batch) as cursor:
            while documents := await cursor.to_list(self.batch):
                writes: list[UpdateOne] = []
                for document in documents:
                    # Encoded now because `apply` may modify the values it receives.
                    read = {name: document[name] for name in self.fields if name in document}
                    before = RawBSONDocument(encode(read, codec_options=CODEC))
                    identity = {"_id": {"$eq": document["_id"]}}
                    changes = self._changes(document)
                    if probe:
                        probe = False
                        await self._probe(collection, identity, changes)
                    # An absent field is absent in both objects, so it differs from null.
                    unchanged = {"$expr": {"$eq": [current, {"$literal": before}]}}
                    change = {"$set": changes, **_raise(self.revision)}
                    writes.append(UpdateOne(identity | unchanged, change))
                check_lease()  # `apply` may have taken long.
                result = await collection.bulk_write(writes, ordered=False)
                done += result.modified_count
                missed = len(writes) - result.matched_count
                skipped += missed
                if not missed:
                    await self._verify(collection, documents)
        return done, skipped

    def _changes(self, document: Document) -> Document:
        changes = dict(self.apply(document))
        if extra := changes.keys() - set(self.fields):
            raise InvalidMigrationError(
                f"{self}: `apply` returned {sorted(extra)}, which `fields` does not declare"
            )
        if not changes:
            raise StillPendingError(f"{self}: `apply` returned nothing for a pending document")
        return changes

    async def _probe(
        self, collection: AsyncCollection[Document], identity: Document, changes: Document
    ) -> None:
        """Compute in the server how the first document would end, before writing any."""
        change = {"$set": {name: {"$literal": value} for name, value in changes.items()}}
        if await _any(collection, [{"$match": identity}, change, {"$match": self.pending}]):
            raise StillPendingError(
                f"{self}: a document would still match `pending` after the change; nothing was "
                "written"
            )

    async def _verify(
        self, collection: AsyncCollection[Document], documents: list[Document]
    ) -> None:
        ids = {"_id": {"$in": [document["_id"] for document in documents]}}
        if await _any(collection, [{"$match": {"$and": [ids, self.pending]}}]):
            raise StillPendingError(
                f"{self}: a document still matches `pending` after the change; stopped at that "
                "batch"
            )


@dataclass(frozen=True, slots=True)
class AddField(Step):
    """Gives a value to the documents that lack a field.

    Undoing it removes the field from every document, also from those that had it before or got
    another value later. That is why it needs confirmation.

    In a path such as `"author.city"`, the documents without an `author` are left as they are.
    """

    collection: str
    field: str
    value: Any
    revision: str | None = None

    def __post_init__(self) -> None:
        _check_collection(self, self.collection)
        _check_field(self, self.field)
        _check_todo(self, self.value)
        _check_revision(self, self.revision, [self.field])

    @property
    def pending(self) -> Document:
        """Documents without the field."""
        missing: Document = {self.field: {"$exists": False}}
        parent = self.field.rpartition(".")[0]
        return {parent: {"$type": "object"}, **missing} if parent else missing

    def signature(self) -> Document:
        return {
            "kind": "add_field",
            "collection": self.collection,
            "field": self.field,
            "value": self.value,
            "revision": self.revision,
        }

    def inverse(self) -> Step:
        return DropField(self.collection, self.field, revision=self.revision)

    async def count(self, scope: Scope) -> int:
        return await scope.collection(self.collection).count_documents(self.pending)

    async def run(self, scope: Scope) -> int:
        change = {"$set": {self.field: self.value}, **_raise(self.revision)}
        result = await durable(scope, self.collection).update_many(self.pending, change)
        return result.modified_count


@dataclass(frozen=True, slots=True)
class Rename(Step):
    """Renames a field. Undoing it gives the old name back.

    The code that uses the old name stops finding the field, so to deploy without stopping copy it
    with `Update` and remove the old one later.
    """

    collection: str
    old: str
    new: str
    revision: str | None = None

    def __post_init__(self) -> None:
        _check_collection(self, self.collection)
        _check_field(self, self.old)
        _check_field(self, self.new)
        _check_revision(self, self.revision, [self.old, self.new])

    @property
    def pending(self) -> Document:
        """Documents that still have the old name."""
        return {self.old: {"$exists": True}}

    def signature(self) -> Document:
        return {
            "kind": "rename",
            "collection": self.collection,
            "old": self.old,
            "new": self.new,
            "revision": self.revision,
        }

    def inverse(self) -> Step:
        return Rename(self.collection, self.new, self.old, self.revision)

    async def count(self, scope: Scope) -> int:
        return await scope.collection(self.collection).count_documents(self.pending)

    async def run(self, scope: Scope) -> int:
        collection = durable(scope, self.collection)
        # `$rename` would replace the new field without a warning.
        free = {**self.pending, self.new: {"$exists": False}}
        change = {"$rename": {self.old: self.new}, **_raise(self.revision)}
        result = await collection.update_many(free, change)
        if await _any(collection, [{"$match": self.pending}]):
            raise StillPendingError(
                f"{self}: some documents have both {self.old!r} and {self.new!r}; they were not "
                "changed"
            )
        return result.modified_count


@dataclass(frozen=True, slots=True)
class Run(Step):
    """Calls your own code, for what the other steps cannot do, such as using two collections.

    Both functions are asynchronous and receive the PyMongo database. `pending` returns how much is
    left, so that a run that stopped can continue; `apply` must leave nothing.

    It needs confirmation unless it says `destructive=False`. Nothing checks that it is true.
    """

    apply: Callable[[AsyncDatabase[Document]], Awaitable[object]]
    pending: Callable[[AsyncDatabase[Document]], Awaitable[int]]
    destructive: bool = attribute(default=True, kw_only=True)

    def __str__(self) -> str:
        return f"Run({_name(self.apply)})"

    def signature(self) -> Document:
        return {"kind": "run", "apply": _name(self.apply), "pending": _name(self.pending)}

    async def count(self, scope: Scope) -> int:
        return await self.pending(_database(scope))

    async def run(self, scope: Scope) -> int:
        database = _database(scope)
        before = await self.pending(database)
        if before:
            await self.apply(database)
            if await self.pending(database):
                raise StillPendingError(f"{self}: `pending` still finds something after `apply`")
        return before


@dataclass(frozen=True, slots=True)
class DropField(Step):
    """Removes a field from every document. MongoDB cannot recover it.

    With `requires`, a filter such as `{"price_cents": {"$exists": True}}`, the field stays in the
    documents that do not match it, and the step fails instead of losing their value.
    """

    collection: str
    field: str
    requires: Mapping[str, Any] | None = None
    revision: str | None = None
    destructive: bool = attribute(default=True, init=False, repr=False)

    def __post_init__(self) -> None:
        _check_collection(self, self.collection)
        _check_field(self, self.field)
        _check_revision(self, self.revision, [self.field])

    @property
    def pending(self) -> Document:
        """Documents that still have the field."""
        return {self.field: {"$exists": True}}

    def signature(self) -> Document:
        return {
            "kind": "drop_field",
            "collection": self.collection,
            "field": self.field,
            "requires": self.requires,
            "revision": self.revision,
        }

    async def count(self, scope: Scope) -> int:
        return await scope.collection(self.collection).count_documents(self.pending)

    async def run(self, scope: Scope) -> int:
        collection = durable(scope, self.collection)
        ready = {"$and": [self.pending, self.requires]} if self.requires else self.pending
        result = await collection.update_many(
            ready, {"$unset": {self.field: ""}, **_raise(self.revision)}
        )
        if self.requires and await _any(collection, [{"$match": self.pending}]):
            raise StillPendingError(
                f"{self}: some documents still have {self.field!r} and do not match `requires`; "
                "they were not changed"
            )
        return result.modified_count


@dataclass(frozen=True, slots=True)
class DropIndex(Step):
    """Removes an index, if its name still belongs to the expected keys."""

    collection: str
    name: str
    keys: Sequence[tuple[str, int | str]]
    destructive: bool = attribute(default=True, init=False, repr=False)

    def __post_init__(self) -> None:
        _check_collection(self, self.collection)

    def signature(self) -> Document:
        return {
            "kind": "drop_index",
            "collection": self.collection,
            "name": self.name,
            "keys": [list(key) for key in self.keys],
        }

    async def count(self, scope: Scope) -> int:
        async with await scope.collection(self.collection).list_indexes() as cursor:
            async for index in cursor:
                if index["name"] == self.name:
                    if list(index["key"].items()) != [tuple(key) for key in self.keys]:
                        raise IndexConflictError(
                            f"{self}: the index {self.name!r} has other keys; it was not removed"
                        )
                    return 1
        return 0

    async def run(self, scope: Scope) -> int:
        pending = await self.count(scope)
        if pending:
            await durable(scope, self.collection).drop_index(self.name)
        return pending


async def _any(collection: AsyncCollection[Document], pipeline: list[Mapping[str, Any]]) -> bool:
    stages = [*pipeline, {"$limit": 1}, {"$project": {"_id": 1}}]
    async with await collection.aggregate(stages) as cursor:
        found: list[Document] = await cursor.to_list(1)
    return bool(found)


def _database(scope: Scope) -> AsyncDatabase[Document]:
    return scope.context.database.with_options(
        codec_options=CODEC,
        read_preference=ReadPreference.PRIMARY,
        write_concern=WriteConcern("majority"),
    )


def _name(function: Any) -> str:
    name: str = getattr(function, "__qualname__", type(function).__qualname__)
    return name


def _check_collection(step: Step, name: str) -> None:
    if name in RESERVED:
        raise InvalidMigrationError(f"{step}: that collection belongs to odeem-migrations")


def _check_pending(step: Step, pending: Mapping[str, Any]) -> None:
    if not pending:
        raise InvalidMigrationError(
            f"{step}: `pending` must tell the documents that are left from those already done"
        )
    _check_todo(step, pending)


def _check_field(step: Step, path: str) -> None:
    _check_todo(step, path)
    names = path.split(".")
    if not all(names) or names[0] == "_id" or any(n.startswith("$") or n == "*" for n in names):
        raise InvalidMigrationError(f"{step}: {path!r} is not a field it can change")


def _raise(revision: str | None) -> Document:
    return {"$inc": {revision: 1}} if revision else {}


def _check_revision(step: Step, revision: str | None, changed: Iterable[str]) -> None:
    if revision is None:
        return
    _check_field(step, revision)
    if "." in revision or revision in {path.split(".")[0] for path in changed}:
        raise InvalidMigrationError(f"{step}: {revision!r} cannot be its `revision`")


def _check_todo(step: Step, value: Any) -> None:
    if _mentions(value, TODO):
        raise InvalidMigrationError(f"{step}: this draft still has a TODO; decide its value")


def _mentions(value: Any, target: Any) -> bool:
    if isinstance(value, Mapping):
        # `$literal` holds data, not expressions.
        return any(_mentions(v, target) for k, v in value.items() if k != "$literal")
    if isinstance(value, (list, tuple)):
        return any(_mentions(v, target) for v in value)
    return bool(value == target)
