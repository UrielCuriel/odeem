"""Applies and reverts migrations, keeps their history and holds the lock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import copy_context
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
    Note,
    UnconfirmedMigrationError,
)
from .migration import Migration, required_by, sort_migrations
from .steps import HISTORY, LEASE, LOCK, Lease, Step, durable, lock_lost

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
    edited: bool = False
    """It is not the same that started here. See `accept_edits` in `migrate()`."""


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
    left: tuple[int, ...] | None = ()
    """What each step had pending again when all of them ended, or `None` if counting failed.

    It is counted after recording the migration, so that a failure here does not undo that.

    It is not zero if something else was writing in the old form, or if a later step undid it.
    That it is zero does not prevent new ones: the old code has to stop first.
    """


async def inspect_migrations(
    migrations: Iterable[Migration], *, count: bool = False, using: OdeemContext | None = None
) -> MigrationPlan:
    """Compare the migrations with the history. Only reads.

    With `count` it also counts what every pending step has left, which reads each collection
    unless an index covers the filter of the step.
    """
    declared = sort_migrations(migrations)
    async with outside_transaction(using) as scope:
        history = await _history(scope)
        found = []
        for migration in declared:
            state = _state(history, migration.id)
            steps = (migration.down or ()) if state == "reverting" else migration.steps
            counts = None
            if count and state != "applied":
                counts = tuple([await step.count(scope) for step in steps])
            finished = history.get(migration.id, {}).get("finished_at")
            edited = _edited(history, migration)
            found.append(MigrationStatus(migration, state, finished, counts, edited))
    known = {migration.id for migration in declared}
    return MigrationPlan(tuple(found), tuple(id for id in history if id not in known))


async def migrate(
    migrations: Iterable[Migration],
    *,
    only: Iterable[str] | None = None,
    confirm: Iterable[str] = (),
    accept_edits: Iterable[str] = (),
    using: OdeemContext | None = None,
) -> tuple[MigrationResult, ...]:
    """Apply what is pending and return it.

    `only` has the ids to apply; those that they require are applied too, and the rest are left
    alone. If it stops for any reason, calling it again continues. `confirm` has the ids with a
    `destructive` step, such as `DropField` or `Run`; if one is missing, nothing runs.

    One that was edited after starting here is refused, because what it already did may not fit
    with the rest. `accept_edits` has the ids where you know that it does. One that is applied
    does not run again.
    """
    declared = sort_migrations(migrations)
    by_id = {migration.id: migration for migration in declared}
    selected = required_by(by_id, by_id if only is None else _known(by_id, _ids(only)))
    confirmed, accepted = _ids(confirm), _known(by_id, _ids(accept_edits))

    def choose(history: Mapping[str, Document]) -> list[Migration]:
        _check_history(declared, selected, history, accepted)
        pending = [m for m in declared if m.id in selected and _state(history, m.id) != "applied"]
        _check_confirmed({m.id: m.steps for m in pending}, confirmed)
        return pending

    def edited(history: Mapping[str, Document]) -> list[Migration]:
        applied = (by_id[id] for id in sorted(accepted) if _state(history, id) == "applied")
        return [migration for migration in applied if _edited(history, migration)]

    async with outside_transaction(using) as scope:
        # Without anything to do, which is the usual case, this is a single read.
        history = await _history(scope)
        if not choose(history) and not edited(history):
            return ()

        async def work() -> tuple[MigrationResult, ...]:
            # Read again: another process may have finished before this one took the lock.
            history = await _history(scope)
            pending = choose(history)
            for migration in edited(history):
                await record(scope, HISTORY, migration.id, {"$set": _identity(migration)})
            return tuple([await _apply(scope, m) for m in pending])

        return await locked(scope, work)


async def revert(
    migrations: Iterable[Migration],
    id: str,
    *,
    confirm: Iterable[str] = (),
    accept_edits: Iterable[str] = (),
    using: OdeemContext | None = None,
) -> MigrationResult:
    """Undo one migration, whichever were applied later, with its `down` steps.

    It fails if an applied one requires it. Afterwards it is pending again. What a step removed is
    not recovered, so a `down` with a `destructive` step needs `confirm` too. `accept_edits` is as
    in `migrate()`.
    """
    declared = sort_migrations(migrations)
    [migration] = [m for m in declared if m.id in _known({m.id: m for m in declared}, {id})]
    if migration.down is None:
        raise IrreversibleMigrationError(f"{id}: it has no `down` steps")
    down = migration.down
    _check_confirmed({id: down}, _ids(confirm))

    async with outside_transaction(using) as scope:

        async def work() -> MigrationResult:
            history = await _history(scope)
            if _state(history, id) == "pending":
                raise MigrationOrderError(f"{id}: it is not applied in this database")
            _check_edited(history, migration, _ids(accept_edits))
            # From the history, because the file of an applied one may have been removed.
            if unknown := [other for other, entry in history.items() if "requires" not in entry]:
                raise ChangedMigrationError(
                    f"{id}: the history does not say what {', '.join(unknown)} require, because an "
                    "older version wrote it; accept them by their id with `up`, with their files"
                )
            users = [other for other, entry in history.items() if id in entry["requires"]]
            if users:
                raise MigrationOrderError(f"{id}: revert first {', '.join(users)}")
            start = {**_identity(migration), "reverting": True}
            await record(scope, HISTORY, id, {"$set": start, "$unset": {"finished_at": ""}})
            changed = await _run_steps(scope, id, down)
            finished = {"_id": id, "token": _token()}
            if not (await durable(scope, HISTORY).delete_one(finished)).deleted_count:
                raise lock_lost()
            return MigrationResult(id, changed, await _left(scope, down))

        return await locked(scope, work)


async def _apply(scope: Scope, migration: Migration) -> MigrationResult:
    start = {
        "$set": _identity(migration),
        "$setOnInsert": {"started_at": datetime.now(UTC)},
    }
    await record(scope, HISTORY, migration.id, start)
    changed = await _run_steps(scope, migration.id, migration.steps)
    await record(scope, HISTORY, migration.id, {"$currentDate": {"finished_at": True}})
    return MigrationResult(migration.id, changed, await _left(scope, migration.steps))


def _identity(migration: Migration) -> Document:
    return {"digest": migration.digest, "requires": list(migration.requires)}


def _token() -> int:
    lease = LEASE.get()
    assert lease is not None
    return lease.token


async def record(scope: Scope, collection: str, id: str, change: Document) -> None:
    """Write in a history, unless a process that took the lock later already did."""
    token = _token()
    change = {**change, "$set": {**change.get("$set", {}), "token": token}}
    try:
        await durable(scope, collection).update_one(
            {"_id": id, "token": {"$not": {"$gt": token}}}, change, upsert=True
        )
    except DuplicateKeyError:
        raise lock_lost() from None


async def _left(scope: Scope, steps: Iterable[Step]) -> tuple[int, ...] | None:
    try:
        return tuple([await step.count(scope) for step in steps])
    except Exception:  # Everything is written and recorded: it must not look like a failure.
        return None


async def _run_steps(scope: Scope, id: str, steps: Iterable[Step]) -> tuple[int, ...]:
    changed = []
    for position, step in enumerate(steps, 1):
        try:
            changed.append(await step.run(scope))
        except Exception as error:
            error.add_note(Note(f"In migration {id!r}, step {position}: {step}"))
            raise
    return tuple(changed)


# ------------------------------------------------------------------------------- history


@asynccontextmanager
async def outside_transaction(using: OdeemContext | None) -> AsyncGenerator[Scope]:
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


def _edited(history: Mapping[str, Document], migration: Migration) -> bool:
    entry = history.get(migration.id)
    return entry is not None and (
        entry.get("digest") != migration.digest or "requires" not in entry
    )


def _ids(ids: Iterable[str]) -> set[str]:
    return {ids} if isinstance(ids, str) else set(ids)


def _known(by_id: Mapping[str, Migration], ids: set[str]) -> set[str]:
    if unknown := sorted(ids - by_id.keys()):
        raise InvalidMigrationError(f"There is no migration {', '.join(unknown)}")
    return ids


def _check_history(
    declared: Sequence[Migration],
    selected: set[str],
    history: Mapping[str, Document],
    accepted: set[str],
) -> None:
    for migration in declared:
        state = _state(history, migration.id)
        # One that stopped halfway does not prevent applying others.
        if state == "applied" or migration.id in selected:
            _check_edited(history, migration, accepted)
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


def _check_edited(
    history: Mapping[str, Document], migration: Migration, accepted: set[str]
) -> None:
    if migration.id not in accepted and _edited(history, migration):
        raise ChangedMigrationError(
            f"{migration.id}: it was edited after it started here, or an older version recorded "
            "it; restore it and write another one, or accept the edit by its id if what is "
            "already done is still right"
        )


def _check_confirmed(steps: Mapping[str, Sequence[Step]], confirmed: set[str]) -> None:
    missing = [
        id
        for id, found in steps.items()
        if id not in confirmed and any(s.destructive for s in found)
    ]
    if missing:
        raise UnconfirmedMigrationError(
            f"This may remove data or indexes: {', '.join(missing)}. Confirm it by its id; nothing "
            "was run"
        )


# ---------------------------------------------------------------------------------- lock


def _expiry() -> Document:
    # The clock of the server, because those of the clients may disagree.
    return {"$add": ["$$NOW", int(_LEASE * 1000)]}


async def _acquire(scope: Scope) -> Lease:
    owner, started = uuid4().hex, asyncio.get_running_loop().time()
    free = {"$lt": [{"$ifNull": ["$expires_at", datetime.fromtimestamp(0, UTC)]}, "$$NOW"]}
    take = {
        "owner": {"$cond": [free, owner, "$owner"]},
        "expires_at": {"$cond": [free, _expiry(), "$expires_at"]},
        "token": {"$cond": [free, {"$add": [{"$ifNull": ["$token", 0]}, 1]}, "$token"]},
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
    return Lease(owner, lock["token"], started + _LEASE)


async def _heartbeat(scope: Scope, lease: Lease) -> None:
    """Renew the lock until cancelled. Return only if it is lost."""
    loop = asyncio.get_running_loop()
    while loop.time() < lease.expires:
        await asyncio.sleep(_LEASE / 4)
        started = loop.time()
        try:
            result = await durable(scope, LOCK).update_one(
                {"_id": _LOCK_ID, "owner": lease.owner}, [{"$set": {"expires_at": _expiry()}}]
            )
        except PyMongoError:
            continue  # It is still ours until it expires.
        if not result.matched_count:
            return
        lease.expires = started + _LEASE


async def locked[T](scope: Scope, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
    lease = await _acquire(scope)
    try:
        return await _with_heartbeat(scope, lease, work())
    finally:
        # The document stays, because the next token must be higher.
        await durable(scope, LOCK).update_one(
            {"_id": _LOCK_ID, "owner": lease.owner}, {"$unset": {"owner": "", "expires_at": ""}}
        )


async def _with_heartbeat[T](scope: Scope, lease: Lease, work: Coroutine[Any, Any, T]) -> T:
    context = copy_context()
    context.run(LEASE.set, lease)
    running = asyncio.create_task(work, context=context)
    heartbeat = asyncio.create_task(_heartbeat(scope, lease))
    try:
        await asyncio.wait({running, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
        if running.done():
            return running.result()
        raise lock_lost()
    finally:
        running.cancel()
        heartbeat.cancel()
        await asyncio.gather(running, heartbeat, return_exceptions=True)
