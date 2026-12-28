"""Runs migrations in order, keeps their history and holds the lock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Coroutine, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import uuid4

from bson import encode
from odeem import OdeemContext
from odeem.context import CODEC, Document, Scope, operation
from odeem.errors import TransactionError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from .errors import (
    ChangedMigrationError,
    InvalidMigrationError,
    MigrationLockedError,
    MigrationOrderError,
    UnconfirmedMigrationError,
)
from .steps import Step, durable

HISTORY = "odeem_migrations"
LOCK = "odeem_migrations_lock"
_LEASE = 60.0
_LOCK_ID = "migrate"


@dataclass(frozen=True, slots=True, init=False)
class Migration:
    """Steps that run in order under a stable `id`. Once finished it must not be edited."""

    id: str
    steps: tuple[Step, ...]

    def __init__(self, id: str, *steps: Step) -> None:
        if not id or not steps:
            raise InvalidMigrationError("A migration needs an id and at least one step")
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "steps", steps)

    @property
    def destructive(self) -> bool:
        """One of its steps removes something, so running it needs confirmation."""
        return any(step.destructive for step in self.steps)

    @property
    def digest(self) -> str:
        """Hash of the declaration. For a function it covers only its name, not its code."""
        steps = {"steps": [step.signature() for step in self.steps]}
        return sha256(encode(steps, codec_options=CODEC)).hexdigest()


@dataclass(frozen=True, slots=True)
class PendingStep:
    """A step that has not finished, and how much it has left right now."""

    step: Step
    count: int
    """Documents or indexes, before running the steps that go first."""


@dataclass(frozen=True, slots=True)
class PendingMigration:
    """A migration that has not finished in this database."""

    migration: Migration
    started: bool
    """A previous run stopped halfway; the next one continues it."""
    steps: tuple[PendingStep, ...]


@dataclass(frozen=True, slots=True)
class MigrationPlan:
    """What `migrate()` would do. Getting it never writes."""

    applied: tuple[str, ...]
    pending: tuple[PendingMigration, ...]
    unknown: tuple[str, ...]
    """Finished in the database and absent from the list."""


@dataclass(frozen=True, slots=True)
class AppliedMigration:
    """A migration finished by this run, with what each step changed in it."""

    id: str
    changed: tuple[int, ...]


async def inspect_migrations(
    migrations: Iterable[Migration], *, using: OdeemContext | None = None
) -> MigrationPlan:
    """Compare the list with the history and count what is pending. Only reads.

    Counting reads each collection once per pending step, unless an index covers its filter.
    """
    declared = _declare(migrations)
    async with _outside_transaction(using) as scope:
        history = await _history(scope)
        pending = _pending(declared, history)
        found = [
            PendingMigration(
                migration,
                migration.id in history,
                tuple([PendingStep(step, await step.count(scope)) for step in migration.steps]),
            )
            for migration in pending
        ]
    ids = {migration.id for migration in declared}
    finished = [id for id, entry in history.items() if "finished_at" in entry]
    return MigrationPlan(
        applied=tuple(id for id in finished if id in ids),
        pending=tuple(found),
        unknown=tuple(id for id in finished if id not in ids),
    )


async def migrate(
    migrations: Iterable[Migration],
    *,
    confirm: Iterable[str] = (),
    using: OdeemContext | None = None,
) -> tuple[AppliedMigration, ...]:
    """Run what is pending, in order, and return what finished.

    If it stops for any reason, calling it again continues. `confirm` names the pending migrations
    that may remove data or indexes; if one is missing, nothing runs.
    """
    declared = _declare(migrations)
    confirmed = {confirm} if isinstance(confirm, str) else set(confirm)
    async with _outside_transaction(using) as scope:
        # Without anything to do, which is the usual case, this is a single read.
        if not _confirmed(_pending(declared, await _history(scope)), confirmed):
            return ()
        owner = await _acquire(scope)
        try:
            return await _with_heartbeat(scope, owner, _run(scope, declared, confirmed))
        finally:
            await durable(scope, LOCK).delete_one({"_id": _LOCK_ID, "owner": owner})


async def _run(
    scope: Scope, declared: Sequence[Migration], confirmed: set[str]
) -> tuple[AppliedMigration, ...]:
    # Read again: another process may have finished between the first read and the lock.
    history = await _history(scope)
    collection = durable(scope, HISTORY)
    order = max((entry["order"] for entry in history.values()), default=0)
    applied = []
    for migration in _confirmed(_pending(declared, history), confirmed):
        order += 1
        await collection.update_one(
            {"_id": migration.id},
            {
                "$set": {"digest": migration.digest, "order": order},
                "$setOnInsert": {"started_at": datetime.now(UTC)},
            },
            upsert=True,
        )
        changed = []
        for position, step in enumerate(migration.steps, 1):
            try:
                changed.append(await step.run(scope))
            except Exception as error:
                error.add_note(f"In migration {migration.id!r}, step {position}: {step}")
                raise
        await collection.update_one({"_id": migration.id}, {"$currentDate": {"finished_at": True}})
        applied.append(AppliedMigration(migration.id, tuple(changed)))
    return tuple(applied)


# ------------------------------------------------------------------------------- history


def _declare(migrations: Iterable[Migration]) -> tuple[Migration, ...]:
    declared = tuple(migrations)
    ids = [migration.id for migration in declared]
    if repeated := sorted({id for id in ids if ids.count(id) > 1}):
        raise InvalidMigrationError(f"Repeated migration ids: {', '.join(repeated)}")
    return declared


@asynccontextmanager
async def _outside_transaction(using: OdeemContext | None) -> AsyncGenerator[Scope]:
    async with operation(using) as scope:
        if scope.session is not None:
            raise TransactionError("Migrations cannot run inside a transaction")
        yield scope


async def _history(scope: Scope) -> dict[str, Document]:
    async with durable(scope, HISTORY).find().sort("order") as cursor:
        return {entry["_id"]: entry async for entry in cursor}


def _pending(
    declared: Sequence[Migration], history: Mapping[str, Document]
) -> tuple[Migration, ...]:
    """Return what is left, after checking that it continues the history."""
    pending: list[Migration] = []
    last_known = 0
    for migration in declared:
        entry = history.get(migration.id)
        if entry is None or "finished_at" not in entry:
            pending.append(migration)
            continue
        if pending:
            raise MigrationOrderError(
                f"{pending[0].id!r} goes before {migration.id!r}, which already finished here; "
                "add new migrations at the end"
            )
        if entry["digest"] != migration.digest:
            raise ChangedMigrationError(
                f"{migration.id!r} already finished here and was edited later; restore it and add "
                "another migration"
            )
        last_known = max(last_known, entry["order"])
    ids = {migration.id for migration in declared}
    # Old migrations may be deleted from the code. Newer ones mean that other code ran here.
    newer = [id for id, e in history.items() if id not in ids and e["order"] > last_known]
    if pending and newer:
        raise MigrationOrderError(
            f"This database has {newer[-1]!r}, which is not in the list and is newer than what the "
            "list has in common with it"
        )
    return tuple(pending)


def _confirmed(pending: tuple[Migration, ...], confirmed: set[str]) -> tuple[Migration, ...]:
    missing = [m.id for m in pending if m.destructive and m.id not in confirmed]
    if missing:
        raise UnconfirmedMigrationError(
            f"These migrations remove data or indexes: {', '.join(missing)}. Pass their ids in "
            "`confirm`; nothing was run"
        )
    return pending


# ---------------------------------------------------------------------------------- lock


def _expiry() -> Document:
    # The clock of the server, because those of the clients may disagree.
    return {"$add": ["$$NOW", int(_LEASE * 1000)]}


async def _acquire(scope: Scope) -> str:
    owner = uuid4().hex
    free = {"$lt": [{"$ifNull": ["$expires_at", datetime.fromtimestamp(0, UTC)]}, "$$NOW"]}
    take = {
        "owner": {"$cond": [free, owner, "$owner"]},
        "expires_at": {"$cond": [free, _expiry(), "$expires_at"]},
    }
    try:
        lock = await durable(scope, LOCK).find_one_and_update(
            {"_id": _LOCK_ID}, [{"$set": take}], upsert=True, return_document=ReturnDocument.AFTER
        )
    except DuplicateKeyError:  # Two processes created it at once.
        lock = None
    if lock is None or lock["owner"] != owner:
        raise MigrationLockedError(
            "Another process is migrating this database. If it died, its lock expires within "
            f"{_LEASE:.0f} seconds"
        )
    return owner


async def _heartbeat(scope: Scope, owner: str) -> None:
    """Renew the lock until cancelled. Return only if it is lost."""
    loop = asyncio.get_running_loop()
    renewed = loop.time()
    while loop.time() - renewed < _LEASE:
        await asyncio.sleep(_LEASE / 4)
        started = loop.time()
        try:
            result = await durable(scope, LOCK).update_one(
                {"_id": _LOCK_ID, "owner": owner}, [{"$set": {"expires_at": _expiry()}}]
            )
        except PyMongoError:
            continue  # It is still ours until it expires.
        if not result.matched_count:
            return
        renewed = started


async def _with_heartbeat[T](scope: Scope, owner: str, work: Coroutine[Any, Any, T]) -> T:
    running = asyncio.create_task(work)
    heartbeat = asyncio.create_task(_heartbeat(scope, owner))
    try:
        await asyncio.wait({running, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
        if running.done():
            return running.result()
        raise MigrationLockedError(
            "The lock was lost, so the migration stopped; run it again to continue"
        )
    finally:
        running.cancel()
        heartbeat.cancel()
        await asyncio.gather(running, heartbeat, return_exceptions=True)
