"""Schedules: each occurrence is enqueued as an ordinary task, by any of the workers."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

import bson
import pymongo
from bson import ObjectId
from odeem import Attr, Embedded, Id, Model, OdeemContext, default, transaction
from odeem.context import CODEC, Document, Scope, current_scope, operation
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.errors import DuplicateKeyError, OperationFailure, PyMongoError

from .calendars import Calendar, describe, latest, next_after
from .common import ANSWER, LAST_ANSWER, LONGEST_WAIT, UNAUTHORIZED, between, is_set
from .errors import CalendarError, InvalidTaskError, WorkerConfigurationError
from .tasks import ACTIVE, Task, checked_data, durable, kind_of, new_document

logger = logging.getLogger("odeem_tasks")

COLLECTION = "odeem_schedules"

_JITTER = 0.2
"""Seconds that spread the workers that wake up for the same occurrence."""
_OVERDUE = timedelta(minutes=1)
_CLASHES = 20


class LastOccurrence(Embedded):
    """What was decided about the last occurrence of a schedule."""

    scheduled: Attr[datetime]
    outcome: Attr[Literal["enqueued", "late", "overlap"]]
    """`late` and `overlap` were skipped: over `late=`, or with the previous task unfinished."""
    decided: Attr[datetime]
    missed_from: Attr[datetime | None] = default(None)
    """The first of the occurrences that were passed over before this one, if there were any."""


class ScheduleRecord(Model, collection=COLLECTION):
    """A schedule as it is stored. A `next` in the past means that no worker runs it."""

    id: Attr[str]
    """Its name."""
    version: Attr[int]
    definition: Attr[str]
    """Hash of its task, its calendar and `late=`."""
    next: Attr[datetime]
    last: Attr[LastOccurrence | None] = default(None)
    task: Attr[Id | None] = default(None)
    """The last task that was enqueued. It may be finished, and so deleted."""


@dataclass(slots=True)
class Schedule:
    name: str
    kind: str
    data: Document
    calendar: Calendar
    version: int
    late: timedelta | None
    definition: str = field(init=False)
    outdated: bool = False
    """Whether it was already said that another worker has a higher version."""
    overdue: datetime | None = None
    """The occurrence already reported because nobody moves it."""

    def __post_init__(self) -> None:
        late = None if self.late is None else self.late.total_seconds()
        whole = {
            "kind": self.kind,
            "data": self.data,
            "calendar": describe(self.calendar),
            "late": late,
        }
        self.definition = hashlib.sha256(bson.encode(whole, codec_options=CODEC)).hexdigest()


@dataclass(frozen=True, slots=True)
class _Stored:
    next: datetime
    task: ObjectId | None
    now: datetime
    """The clock of the server when it was read."""


class _Moved(Exception):
    """Another worker decided about the occurrence first."""


def declared(
    name: str, task: Task, calendar: Calendar, version: int, late: timedelta | None
) -> Schedule:
    if not isinstance(name, str) or not 0 < len(name) <= 100:
        raise InvalidTaskError("The name of a schedule must be a text of 1 to 100 characters")
    if not isinstance(version, int) or isinstance(version, bool) or not 1 <= version < 2**31:
        raise InvalidTaskError(f"{name}: version= must be a whole number from 1")
    if not callable(calendar):
        raise InvalidTaskError(f"{name}: the calendar must be every(), daily()... or a function")
    if late is not None:
        between("late", late, timedelta(minutes=1), timedelta(days=366))
    return Schedule(name, kind_of(type(task)), checked_data(task), calendar, version, late)


class Scheduler:
    """Follows the schedules of a worker, each one on its own so that a failure stops only one."""

    def __init__(self, context: OdeemContext, stopping: asyncio.Event) -> None:
        self._context = context
        self._stopping = stopping
        self._schedules: dict[str, Schedule] = {}
        self._following: list[asyncio.Task[None]] = []

    def add(self, schedule: Schedule) -> None:
        if schedule.name in self._schedules:
            raise InvalidTaskError(f"{schedule.name}: this worker already has that schedule")
        self._schedules[schedule.name] = schedule

    def check_kinds(self, handled: Iterable[str]) -> None:
        kinds = set(handled)
        for schedule in self._schedules.values():
            if schedule.kind not in kinds:
                raise InvalidTaskError(
                    f"{schedule.name}: this worker does not handle {schedule.kind}"
                )

    async def prepare(self) -> None:
        """Store the schedules that are new or have a higher version."""
        if not self._schedules:
            return
        hello = await self._context.database.client.admin.command("hello")
        if "setName" not in hello and hello.get("msg") != "isdbgrid":
            raise WorkerConfigurationError("A worker with schedules needs a replica set")
        for schedule in self._schedules.values():
            await self._agree(schedule)

    async def look_once(self) -> None:
        """Enqueue what is due now."""
        for schedule in self._schedules.values():
            while True:
                try:
                    await self._look(schedule)
                    break
                except PyMongoError as error:
                    if not _is_conflict(error) or await is_set(self._stopping, _JITTER):
                        raise

    def start(self, on_failure: Any) -> None:
        for schedule in self._schedules.values():
            following = asyncio.create_task(self._follow(schedule))
            following.add_done_callback(on_failure)
            self._following.append(following)

    async def end(self) -> None:
        """Wait a little for what is being decided. Raises what stopped a schedule, if anything."""
        following, self._following = self._following, []
        if not following:
            return
        _, left = await asyncio.wait(following, timeout=LAST_ANSWER)
        for one in left:
            one.cancel()  # Its transaction, if any, is aborted.
        if left:
            await asyncio.wait(left, timeout=ANSWER)
        for one in following:
            if one.done() and not one.cancelled() and (error := one.exception()) is not None:
                raise error

    async def _follow(self, schedule: Schedule) -> None:
        errors = 0
        while not self._stopping.is_set():
            try:
                wait = await self._look(schedule) + random.uniform(0, _JITTER)
                errors = 0
            except Exception as error:
                if isinstance(error, OperationFailure) and error.code == UNAUTHORIZED:
                    raise  # Waiting does not fix it.
                errors += 1
                wait = min(_JITTER * 2 ** min(errors, 10), LONGEST_WAIT) * random.uniform(0.5, 1)
                if isinstance(error, PyMongoError) and _is_conflict(error) and errors < 5:
                    logger.debug("%s: another worker is deciding", schedule.name)
                elif isinstance(error, CalendarError | WorkerConfigurationError):
                    wait = LONGEST_WAIT
                    logger.error("%s", error)
                else:
                    logger.warning(
                        "The schedule %s could not be followed: %s",
                        schedule.name,
                        type(error).__name__,
                    )
            await is_set(self._stopping, wait)

    async def _look(self, schedule: Schedule) -> float:
        """Decide about the occurrence that is due, if any. Returns how many seconds to wait."""
        stored = await self._agree(schedule)
        if stored is None:
            return LONGEST_WAIT
        following = stored.next
        if stored.next <= stored.now:
            try:
                scheduled, following = latest(schedule.calendar, stored.next, stored.now)
            except CalendarError as error:
                raise CalendarError(f"{schedule.name}: {error}") from error
            try:
                await self._decide(schedule, stored, scheduled, following)
            except _Moved:
                return 0
        return min(max((following - stored.now).total_seconds(), 0), LONGEST_WAIT)

    async def _agree(self, schedule: Schedule) -> _Stored | None:
        """What is stored, once it is this version. `None` if it is a higher one."""
        name = schedule.name
        fields = {"version": 1, "definition": 1, "next": 1, "task": 1, "now": "$$NOW"}
        async with self._context.scope(), operation(None) as scope:
            records = durable(scope, COLLECTION)
            for _ in range(_CLASHES):
                with pymongo.timeout(ANSWER):
                    found = await records.find_one({"_id": name}, fields)
                    if found is None:
                        await self._add(schedule, records, await _server_now(scope))
                        continue
                    version, following = found.get("version"), found.get("next")
                    if not isinstance(version, int) or not isinstance(following, datetime):
                        raise WorkerConfigurationError(f"{name}: what is stored cannot be read")
                    if version < schedule.version:
                        await self._replace(schedule, records, version, found["now"])
                        continue
                if version > schedule.version:
                    self._leave(schedule, following, found["now"])
                    return None
                if found.get("definition") != schedule.definition:
                    raise WorkerConfigurationError(
                        f"{name}: its task, calendar or late= changed; raise its version="
                    )
                return _Stored(following, found.get("task"), found["now"])
        raise WorkerConfigurationError(f"{name}: other workers keep changing it")

    async def _add(
        self, schedule: Schedule, records: AsyncCollection[Document], now: datetime
    ) -> None:
        document = {
            "_id": schedule.name,
            "version": schedule.version,
            "definition": schedule.definition,
            "next": self._first(schedule, now),
        }
        try:
            await records.insert_one(document)
        except DuplicateKeyError:
            pass  # Another worker declared it at once.

    async def _replace(
        self, schedule: Schedule, records: AsyncCollection[Document], old: int, now: datetime
    ) -> None:
        first = self._first(schedule, now)
        change = {
            "version": schedule.version,
            "definition": schedule.definition,
            # What was already due is kept, for the new definition.
            "next": {"$cond": [{"$lte": ["$next", "$$NOW"]}, "$next", first]},
        }
        await records.update_one({"_id": schedule.name, "version": old}, [{"$set": change}])

    def _first(self, schedule: Schedule, now: datetime) -> datetime:
        try:
            return next_after(schedule.calendar, now)
        except CalendarError as error:
            raise CalendarError(f"{schedule.name}: {error}") from error

    def _leave(self, schedule: Schedule, following: datetime, now: datetime) -> None:
        if not schedule.outdated:
            schedule.outdated = True
            logger.warning(
                "%s has a higher version than the %s of this worker, which leaves it alone",
                schedule.name,
                schedule.version,
            )
        if now - following > _OVERDUE and schedule.overdue != following:
            schedule.overdue = following
            logger.error(
                "%s is late and no worker with its version runs it. If you went back to old code, "
                "raise its version=",
                schedule.name,
            )

    async def _decide(
        self, schedule: Schedule, stored: _Stored, scheduled: datetime, following: datetime
    ) -> None:
        """Move the date and enqueue the task, or record why not: both or neither."""
        async with self._context.scope():
            with pymongo.timeout(ANSWER):
                async with transaction():
                    scope = current_scope()
                    queue = durable(scope)
                    outcome = "enqueued"
                    if schedule.late is not None and stored.now - scheduled > schedule.late:
                        outcome = "late"
                    elif stored.task is not None and await queue.find_one(
                        {"_id": stored.task, "due": ACTIVE}, {"_id": 1}, session=scope.session
                    ):
                        outcome = "overlap"
                    last: Document = {
                        "scheduled": scheduled,
                        "outcome": outcome,
                        "decided": stored.now,
                    }
                    if scheduled != stored.next:
                        last["missed_from"] = stored.next
                    change: Document = {"next": following, "last": last}
                    task: Document | None = None
                    if outcome == "enqueued":
                        task = new_document(schedule.kind, schedule.data, stored.now, stored.now)
                        task["scheduled"] = scheduled
                        change["task"] = task["_id"]
                    # The rivals conflict here, or find that it has moved.
                    moved = await durable(scope, COLLECTION).update_one(
                        {"_id": schedule.name, "version": schedule.version, "next": stored.next},
                        {"$set": change},
                        session=scope.session,
                    )
                    if not moved.matched_count:
                        raise _Moved
                    if task is not None:
                        await queue.insert_one(task, session=scope.session)
        if outcome != "enqueued":
            logger.warning("%s: an occurrence was skipped: %s", schedule.name, outcome)


def _is_conflict(error: PyMongoError) -> bool:
    return error.has_error_label("TransientTransactionError") and isinstance(
        error, OperationFailure
    )


async def _server_now(scope: Scope) -> datetime:
    hello = await scope.context.database.client.admin.command("hello", codec_options=CODEC)
    now: datetime = hello["localTime"]
    return now
