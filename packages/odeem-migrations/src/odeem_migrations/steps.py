"""The changes a migration is made of. Building one performs no IO."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from bson import encode
from bson.raw_bson import RawBSONDocument
from odeem.context import CODEC, Document, Scope
from pymongo import ReadPreference, UpdateOne
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.write_concern import WriteConcern

from .errors import IndexConflictError, InvalidMigrationError, StillPendingError

_MAX_PASSES = 10


def durable(scope: Scope, name: str) -> AsyncCollection[Document]:
    """Collection that reads from the primary and whose writes survive a failover.

    Otherwise a migration could be recorded as finished without what it wrote.
    """
    return scope.collection(name).with_options(
        read_preference=ReadPreference.PRIMARY, write_concern=WriteConcern("majority")
    )


@dataclass(frozen=True, slots=True)
class Step(ABC):
    """One change to one collection. Running it again when nothing is pending does nothing."""

    collection: str
    destructive: ClassVar[bool] = False
    """It removes something that cannot be recovered, so it needs confirmation."""

    def __str__(self) -> str:
        return f"{type(self).__name__}({self.collection!r})"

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
    """

    pending: Mapping[str, Any]
    set: Mapping[str, Any]

    def __post_init__(self) -> None:
        _check_pending(self, self.pending)
        if not self.set or any(name.startswith("$") for name in self.set):
            raise InvalidMigrationError(f"{self}: `set` needs field names and their expressions")
        if _mentions_remove(self.set):
            raise InvalidMigrationError(f"{self}: use DropField to remove a field")

    def signature(self) -> Document:
        return {
            "kind": "update",
            "collection": self.collection,
            "pending": self.pending,
            "set": self.set,
        }

    async def count(self, scope: Scope) -> int:
        return await scope.collection(self.collection).count_documents(self.pending)

    async def run(self, scope: Scope) -> int:
        collection = durable(scope, self.collection)
        change = {"$set": self.set}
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
    read and computed again instead of being overwritten.
    """

    pending: Mapping[str, Any]
    fields: Sequence[str]
    apply: Callable[[Document], Mapping[str, Any]]
    batch: int = 1000

    def __post_init__(self) -> None:
        _check_pending(self, self.pending)
        if isinstance(self.fields, str) or not self.fields:
            raise InvalidMigrationError(f"{self}: `fields` is a list of field names")
        for name in self.fields:
            _check_field(self, name)
        if self.batch < 1:
            raise InvalidMigrationError(f"{self}: `batch` must be positive")

    def signature(self) -> Document:
        return {
            "kind": "transform",
            "collection": self.collection,
            "pending": self.pending,
            "fields": list(self.fields),
            "apply": getattr(self.apply, "__qualname__", type(self.apply).__qualname__),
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
                    writes.append(UpdateOne(identity | unchanged, {"$set": changes}))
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
class DropField(Step):
    """Removes a field from every document. MongoDB cannot recover it.

    With `requires`, a filter such as `{"price_cents": {"$exists": True}}`, the field stays in the
    documents that do not match it, and the step fails instead of losing their value.
    """

    field: str
    requires: Mapping[str, Any] | None = None
    destructive: ClassVar[bool] = True

    def __post_init__(self) -> None:
        _check_field(self, self.field)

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
        }

    async def count(self, scope: Scope) -> int:
        return await scope.collection(self.collection).count_documents(self.pending)

    async def run(self, scope: Scope) -> int:
        collection = durable(scope, self.collection)
        ready = {"$and": [self.pending, self.requires]} if self.requires else self.pending
        result = await collection.update_many(ready, {"$unset": {self.field: ""}})
        if self.requires and await _any(collection, [{"$match": self.pending}]):
            raise StillPendingError(
                f"{self}: some documents still have {self.field!r} and do not match `requires`; "
                "they were not changed"
            )
        return result.modified_count


@dataclass(frozen=True, slots=True)
class DropIndex(Step):
    """Removes an index, if its name still belongs to the expected keys."""

    name: str
    keys: Sequence[tuple[str, int | str]]
    destructive: ClassVar[bool] = True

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


def _check_pending(step: Step, pending: Mapping[str, Any]) -> None:
    if not pending:
        raise InvalidMigrationError(
            f"{step}: `pending` must tell the documents that are left from those already done"
        )


def _check_field(step: Step, name: str) -> None:
    if not name or name == "_id" or name.startswith("$") or "." in name:
        raise InvalidMigrationError(f"{step}: {name!r} is not a top-level field it can change")


def _mentions_remove(value: Any) -> bool:
    if isinstance(value, Mapping):
        # `$literal` holds data, not expressions.
        return any(_mentions_remove(v) for k, v in value.items() if k != "$literal")
    if isinstance(value, (list, tuple)):
        return any(_mentions_remove(v) for v in value)
    return bool(value == "$$REMOVE")
