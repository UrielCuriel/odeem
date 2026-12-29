"""Applies and reverts migrations, keeps their history and holds the lock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from odeem import OdeemContext
from odeem.context import Document, Scope, operation
from odeem.errors import TransactionError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from .errors import (
    ChangedMigrationError,
    InvalidMigrationError,
    IrreversibleMigrationError,
    MigrationLockedError,
    MigrationOrderError,
    UnconfirmedMigrationError,
)
from .migration import Migration, required_by, sort_migrations
from .steps import Step, durable

HISTORY = "odeem_migrations"
LOCK = "odeem_migrations_lock"
_LEASE = 60.0
_LOCK_ID = "migrate"


type State = Literal["pending", "started", "applied", "reverting"]


@dataclass(frozen=True, slots=True)
class MigrationStatus:
    """How a migration is in one database.

    `started` and `reverting` mean that a run stopped halfway: running it again continues.
    """

    migration: Migration
    state: State
    finished_at: datetime | None = None
    counts: tuple[int, ...] | None = None
    """What each step has left now, before running those that go first. Only if asked for."""


@dataclass(frozen=True, slots=True)
class MigrationPlan:
    """The declared migrations against the history of a database. Getting it never writes."""

    migrations: tuple[MigrationStatus, ...]
    unknown: tuple[str, ...]
    """In the history and absent from the code."""

    @property
    def pending(self) -> tuple[MigrationStatus, ...]:
        """Those that are not applied, in the order they would run."""
        return tuple(status for status in self.migrations if status.state != "applied")


@dataclass(frozen=True, slots=True)
class MigrationResult:
    """A migration that this run applied or reverted, with what each step changed in it."""

    id: str
    changed: tuple[int, ...]


async def inspect_migrations(
    migrations: Iterable[Migration], *, count: bool = False, using: OdeemContext | None = None
) -> MigrationPlan:
    """Compare the migrations with the history. Only reads.

    With `count` it also counts what every pending step has left, which reads each collection
    unless an index covers the filter of the step.
    """
    declared = sort_migrations(migrations)
    async with _outside_transaction(using) as scope:
        history = await _history(scope)
        found = []
        for migration in declared:
            state = _state(history, migration.id)
            steps = (migration.down or ()) if state == "reverting" else migration.steps
            counts = None
            if count and state != "applied":
                counts = tuple([await step.count(scope) for step in steps])
            finished = history.get(migration.id, {}).get("finished_at")
            found.append(MigrationStatus(migration, state, finished, counts))
    known = {migration.id for migration in declared}
    return MigrationPlan(tuple(found), tuple(id for id in history if id not in known))


async def migrate(
    migrations: Iterable[Migration],
    *,
    only: Iterable[str] | None = None,
    confirm: Iterable[str] = (),
    using: OdeemContext | None = None,
) -> tuple[MigrationResult, ...]:
    """Apply what is pending and return it.

    `only` has the ids to apply; those that they require are applied too, and the rest are left
    alone. If it stops for any reason, calling it again continues. `confirm` has the ids that may
    remove data or indexes; if one is missing, nothing runs.
    """
    declared = sort_migrations(migrations)
    by_id = {migration.id: migration for migration in declared}
    selected = required_by(by_id, by_id if only is None else _known(by_id, _ids(only)))
    confirmed = _ids(confirm)

    def choose(history: Mapping[str, Document]) -> list[Migration]:
        _check_history(declared, selected, history)
        pending = [m for m in declared if m.id in selected and _state(history, m.id) != "applied"]
        _check_confirmed({m.id: m.steps for m in pending}, confirmed)
        return pending

    async with _outside_transaction(using) as scope:
        # Without anything to do, which is the usual case, this is a single read.
        if not choose(await _history(scope)):
            return ()

        async def work() -> tuple[MigrationResult, ...]:
            # Read again: another process may have finished before this one took the lock.
            return tuple([await _apply(scope, m) for m in choose(await _history(scope))])

        return await _locked(scope, work)


async def revert(
    migrations: Iterable[Migration],
    id: str,
    *,
    confirm: Iterable[str] = (),
    using: OdeemContext | None = None,
) -> MigrationResult:
    """Undo one migration, whichever were applied later, with its `down` steps.

    It fails if an applied one requires it. Afterwards it is pending again. What a step removed is
    not recovered, so a `down` that removes something needs `confirm` too.
    """
    declared = sort_migrations(migrations)
    [migration] = [m for m in declared if m.id in _known({m.id: m for m in declared}, {id})]
    if migration.down is None:
        raise IrreversibleMigrationError(f"{id}: it has no `down` steps")
    down = migration.down
    _check_confirmed({id: down}, _ids(confirm))

    async with _outside_transaction(using) as scope:

        async def work() -> MigrationResult:
            history = await _history(scope)
            if _state(history, id) == "pending":
                raise MigrationOrderError(f"{id}: it is not applied in this database")
            users = [m.id for m in declared if id in m.requires and m.id in history]
            if users:
                raise MigrationOrderError(f"{id}: revert first {', '.join(users)}")
            collection = durable(scope, HISTORY)
            await collection.update_one(
                {"_id": id}, {"$set": {"reverting": True}, "$unset": {"finished_at": ""}}
            )
            changed = await _run_steps(scope, id, down)
            await collection.delete_one({"_id": id})
            return MigrationResult(id, changed)

        return await _locked(scope, work)


async def _apply(scope: Scope, migration: Migration) -> MigrationResult:
    collection = durable(scope, HISTORY)
    await collection.update_one(
        {"_id": migration.id},
        {
            "$set": {"digest": migration.digest},
            "$setOnInsert": {"started_at": datetime.now(UTC)},
        },
        upsert=True,
    )
    changed = await _run_steps(scope, migration.id, migration.steps)
    await collection.update_one({"_id": migration.id}, {"$currentDate": {"finished_at": True}})
    return MigrationResult(migration.id, changed)


async def _run_steps(scope: Scope, id: str, steps: Iterable[Step]) -> tuple[int, ...]:
    changed = []
    for position, step in enumerate(steps, 1):
        try:
            changed.append(await step.run(scope))
        except Exception as error:
            error.add_note(f"In migration {id!r}, step {position}: {step}")
            raise
    return tuple(changed)


# ------------------------------------------------------------------------------- history


@asynccontextmanager
async def _outside_transaction(using: OdeemContext | None) -> AsyncGenerator[Scope]:
    async with operation(using) as scope:
        if scope.session is not None:
            raise TransactionError("Migrations cannot run inside a transaction")
        yield scope


async def _history(scope: Scope) -> dict[str, Document]:
    async with durable(scope, HISTORY).find().sort("started_at") as cursor:
        return {entry["_id"]: entry async for entry in cursor}


def _state(history: Mapping[str, Document], id: str) -> State:
    entry = history.get(id)
    if entry is None:
        return "pending"
    if entry.get("reverting"):
        return "reverting"
    return "applied" if "finished_at" in entry else "started"


def _ids(ids: Iterable[str]) -> set[str]:
    return {ids} if isinstance(ids, str) else set(ids)


def _known(by_id: Mapping[str, Migration], ids: set[str]) -> set[str]:
    if unknown := sorted(ids - by_id.keys()):
        raise InvalidMigrationError(f"There is no migration {', '.join(unknown)}")
    return ids


def _check_history(
    declared: Sequence[Migration], selected: set[str], history: Mapping[str, Document]
) -> None:
    for migration in declared:
        state = _state(history, migration.id)
        if state == "applied" and history[migration.id]["digest"] != migration.digest:
            raise ChangedMigrationError(
                f"{migration.id}: it was edited after being applied here; restore it and write "
                "another one"
            )
        if state == "reverting" and migration.id in selected:
            raise MigrationOrderError(f"{migration.id}: finish reverting it first")
    # An old file may be deleted once every database has it applied.
    ids = {migration.id for migration in declared}
    missing = sorted(id for id in selected - ids if _state(history, id) != "applied")
    if missing:
        raise MigrationOrderError(
            f"{', '.join(missing)}: required by another migration, but it is neither in the code "
            "nor applied"
        )


def _check_confirmed(steps: Mapping[str, Sequence[Step]], confirmed: set[str]) -> None:
    missing = [
        id
        for id, found in steps.items()
        if id not in confirmed and any(s.destructive for s in found)
    ]
    if missing:
        raise UnconfirmedMigrationError(
            f"This removes data or indexes: {', '.join(missing)}. Confirm it by its id; nothing "
            "was run"
        )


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


async def _locked[T](scope: Scope, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
    owner = await _acquire(scope)
    try:
        return await _with_heartbeat(scope, owner, work())
    finally:
        await durable(scope, LOCK).delete_one({"_id": _LOCK_ID, "owner": owner})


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
