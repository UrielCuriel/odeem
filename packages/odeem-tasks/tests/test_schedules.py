import asyncio
import signal
import sys
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from bson import ObjectId
from faults import proxy
from kinds import Note, Other, create_indexes, no_wait, often, records, strict, until, worker
from odeem import OdeemContext
from odeem.context import CODEC
from odeem.errors import UnknownCommitResultError
from odeem_tasks import (
    Calendar,
    CalendarError,
    InvalidTaskError,
    Run,
    ScheduleRecord,
    TaskRecord,
    Worker,
    WorkerConfigurationError,
    cancel,
    daily,
    every,
    retry,
)
from odeem_tasks.calendars import next_after
from odeem_tasks.schedules import Schedule

HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)
hourly = every(HOUR)


def scheduled(
    context: OdeemContext, calendar: Calendar = hourly, task: Any = None, **options: Any
) -> Worker:
    one = worker(context)
    one.handles(Note)(_nothing)
    one.handles(Other)(_nothing)
    one.schedule("s", task or Note(text="a"), calendar, **options)
    return one


async def _nothing(task: Any, run: Run) -> None: ...


async def look(one: Worker) -> None:
    """Only decide about the schedules, without running what is enqueued."""
    await one._scheduler.prepare()
    await one._scheduler.look_once()


async def record(context: OdeemContext) -> ScheduleRecord:
    return await ScheduleRecord.find().one(using=context)


async def now_of(context: OdeemContext) -> datetime:
    hello = await context.database.client.admin.command("hello", codec_options=CODEC)
    now: datetime = hello["localTime"]
    return now


async def make_due(context: OdeemContext, ago: timedelta) -> datetime:
    """Move the next date to the occurrence that there was `ago`."""
    date = next_after(hourly, await now_of(context) - ago - HOUR)
    await context.database.odeem_schedules.update_one({}, {"$set": {"next": date}})
    return date


async def test_waits_for_the_first_and_enqueues_once(queue: OdeemContext) -> None:
    seen: list[tuple[str, datetime | None]] = []
    one = worker(queue)

    @one.handles(Note)
    async def note(task: Note, run: Run) -> None:
        seen.append((task.text, run.scheduled))

    one.schedule("s", Note(text="a"), hourly)
    await one.run(until_idle=True)
    assert seen == []
    stored = await record(queue)
    assert (stored.id, stored.version, stored.last, stored.task) == ("s", 1, None, None)
    assert timedelta(0) < stored.next - await now_of(queue) <= HOUR

    date = await make_due(queue, timedelta(0))
    await one.run(until_idle=True)
    await one.run(until_idle=True)
    await Note(text="by hand").enqueue(using=queue)
    await one.run(until_idle=True)
    assert seen == [("a", date), ("by hand", None)]
    stored = await record(queue)
    assert stored.next == date + HOUR and stored.last is not None
    assert (stored.last.scheduled, stored.last.outcome) == (date, "enqueued")
    assert stored.last.missed_from is None


async def test_the_date_does_not_change_in_a_retry(queue: OdeemContext) -> None:
    seen: list[Any] = []
    one = worker(queue)

    @one.handles(Note, backoff=no_wait, attempts=2)
    async def note(task: Note, run: Run) -> None:
        seen.append((run.attempt, run.scheduled))
        raise ValueError

    one.schedule("s", Note(text="a"), hourly)
    await look(one)
    date = await make_due(queue, timedelta(0))
    await one.run(until_idle=True)
    assert seen == [(1, date), (2, date)]
    [task] = await records(queue)
    assert task.scheduled == date and task.failed is not None  # It stays visible.


async def test_only_the_latest_missed(queue: OdeemContext) -> None:
    one = scheduled(queue)
    await look(one)
    first = await make_due(queue, HOUR * 9)
    await look(one)
    [task] = await records(queue)
    stored = await record(queue)
    assert task.scheduled == first + HOUR * 9 == stored.next - HOUR
    assert stored.last is not None and stored.last.missed_from == first


async def test_late(queue: OdeemContext) -> None:
    def moments(after: datetime) -> datetime:
        return next(d for d in dates if d > after)

    now = await now_of(queue)
    dates = [now - MINUTE * 10, now + HOUR]
    one = scheduled(queue, moments, late=MINUTE * 9)
    await look(one)
    await queue.database.odeem_schedules.update_one({}, {"$set": {"next": dates[0]}})
    await look(one)
    stored = await record(queue)
    assert stored.last is not None and stored.last.outcome == "late"
    assert stored.next == dates[1] and await records(queue) == []

    await queue.database.odeem_schedules.delete_many({})
    one = scheduled(queue, moments, late=MINUTE * 11)
    await look(one)
    await queue.database.odeem_schedules.update_one({}, {"$set": {"next": dates[0]}})
    await look(one)
    assert len(await records(queue)) == 1


async def test_skips_while_the_previous_one_has_not_finished(queue: OdeemContext) -> None:
    # The keys of the application do not matter, not even with the name of the schedule.
    await Note(text="b").enqueue(key="s", using=queue)
    one = scheduled(queue)
    await look(one)
    await make_due(queue, timedelta(0))
    await look(one)
    first = (await record(queue)).task
    assert first is not None and len(await records(queue)) == 2

    date = await make_due(queue, timedelta(0))
    # A new version does not overlap with the old one either, even if the kind is another.
    other = scheduled(queue, task=Other(), version=2)
    await look(other)
    stored = await record(queue)
    assert stored.last is not None and stored.last.outcome == "overlap"
    assert (stored.task, stored.next) == (first, date + HOUR)
    assert len(await records(queue)) == 2

    await cancel(first, using=queue)
    await make_due(queue, timedelta(0))
    await look(other)
    assert [r.kind for r in await records(queue)] == ["note", "other"]


async def test_a_failed_one_does_not_block(queue: OdeemContext) -> None:
    one = scheduled(queue)
    await look(one)
    await make_due(queue, timedelta(0))
    await look(one)
    await queue.database.odeem_tasks.update_one(
        {}, {"$set": {"failed": datetime.now(UTC)}, "$unset": {"due": 1}}
    )
    await make_due(queue, timedelta(0))
    await look(one)
    old, new = await records(queue)
    assert new.due is not None
    assert await retry(old.id, using=queue)  # Whoever does it accepts that they overlap.


async def test_two_schedules_of_a_kind(queue: OdeemContext) -> None:
    one = scheduled(queue)
    one.schedule("t", Note(text="b"), hourly)
    await look(one)
    now = await now_of(queue)
    await queue.database.odeem_schedules.update_many({}, {"$set": {"next": now}})
    await look(one)
    assert [r.data["text"] for r in await records(queue)] == ["a", "b"]


# Versions


async def test_higher_version_replaces_once(
    queue: OdeemContext, caplog: pytest.LogCaptureFixture
) -> None:
    old = scheduled(queue)
    new = scheduled(queue, daily(time(3), zone="UTC"), Note(text="b"), version=2)
    await look(old)
    await look(new)
    stored = await record(queue)
    assert stored.version == 2 and stored.next.hour == 3
    await look(new)
    await look(old)  # It restarts, and changes nothing.
    assert await record(queue) == stored
    assert "higher version" in caplog.text and "is late" not in caplog.text

    await make_due(queue, HOUR * 3)
    for _ in range(2):
        await look(old)
    assert await records(queue) == []
    assert caplog.text.count("is late") == 1
    # What was due is kept, for the new definition.
    newest = scheduled(queue, task=Note(text="c"), version=3)
    await look(newest)
    assert [r.data["text"] for r in await records(queue)] == ["c"]


async def test_many_workers_of_two_versions_start_at_once(queue: OdeemContext) -> None:
    await queue.database.create_collection("odeem_schedules")
    workers = [scheduled(queue, version=1 + n % 2, task=Note(text=str(n % 2))) for n in range(20)]
    await asyncio.gather(*(one._scheduler.prepare() for one in workers))
    stored = await record(queue)
    assert stored.version == 2
    await make_due(queue, timedelta(0))
    await asyncio.gather(*(one._scheduler.look_once() for one in workers))
    assert [r.data["text"] for r in await records(queue)] == ["1"]


@pytest.mark.parametrize(
    "change",
    [
        {"calendar": every(MINUTE)},
        {"task": Note(text="secret")},
        {"task": Other()},
        {"late": HOUR},
    ],
)
async def test_a_change_without_a_version(queue: OdeemContext, change: Any) -> None:
    await look(scheduled(queue))
    await look(scheduled(queue))  # The same one is not a change.
    with pytest.raises(WorkerConfigurationError, match="s: .*raise its version=") as caught:
        await scheduled(queue, **change).run()
    assert "secret" not in str(caught.value)


async def test_deleted_and_declared_again(queue: OdeemContext) -> None:
    one = scheduled(queue)
    await look(one)
    await make_due(queue, HOUR * 5)
    await ScheduleRecord.delete().where(ScheduleRecord.id.eq("s")).one(using=queue)
    await look(one)  # Also by a worker that was already running.
    stored = await record(queue)
    assert stored.next > await now_of(queue) and await records(queue) == []


# Several workers and failures


async def test_one_of_many_workers_enqueues(queue: OdeemContext) -> None:
    workers = [scheduled(queue) for _ in range(12)]
    await look(workers[0])
    for turn in range(1, 6):
        await make_due(queue, timedelta(0))
        await asyncio.gather(*(one._scheduler.look_once() for one in workers))
        assert len(await records(queue)) == 1, turn
        await queue.database.odeem_tasks.delete_many({})


async def test_runs_on_time_until_stopped(queue: OdeemContext) -> None:
    seen: list[Any] = []
    workers = [worker(queue) for _ in range(3)]
    for one in workers:

        @one.handles(Note)
        async def note(task: Note, run: Run) -> None:
            assert run.scheduled is not None
            seen.append((run.scheduled, datetime.now(UTC) - run.scheduled))

        one.schedule("s", Note(text="a"), often)
    running = [asyncio.create_task(one.run()) for one in workers]
    await until(lambda: len(seen) >= 5)
    for one in workers:
        one.stop()
    async with asyncio.timeout(2):
        await asyncio.gather(*running)
    dates = [date for date, _ in seen]
    assert len(set(dates)) == len(dates)
    assert max(delay for _, delay in seen) < timedelta(seconds=2)


async def test_processes_killed_do_not_repeat(queue: OdeemContext) -> None:
    host, port = await queue.database.client.address  # type: ignore[misc]
    url = f"mongodb://{host}:{port}/?directConnection=true"
    script = str(Path(__file__).with_name("victim.py"))

    async def start() -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable, script, url, queue.database.name, "schedule", "1"
        )

    processes = [await start() for _ in range(3)]
    try:
        await until(lambda: queue.database.done.count_documents({}))
        for turn in range(6):
            await asyncio.sleep(0.4)
            processes[turn % 3].send_signal(signal.SIGKILL)
            await processes[turn % 3].wait()
            processes[turn % 3] = await start()
    finally:
        for process in processes:
            process.kill()
            await process.wait()
    dates = sorted([d["scheduled"] async for d in queue.database.done.find()])
    # They have `attempts=1`, so a repeated date would be another task and not a retry.
    assert len(dates) >= 3 and len(set(dates)) == len(dates)
    assert all(b > a for a, b in pairwise(dates))


@asynccontextmanager
async def _behind_proxy(queue: OdeemContext) -> AsyncIterator[tuple[Any, OdeemContext]]:
    host, port = await queue.database.client.address  # type: ignore[misc]
    async with proxy(host, port) as middle, strict(queue, middle.url) as context:
        yield middle, context


async def test_commit_without_an_answer(
    queue: OdeemContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _behind_proxy(queue) as (middle, context):
        one = scheduled(context)
        await look(one)
        date = await make_due(queue, timedelta(0))
        middle.drop(lambda request: b"commitTransaction" in request, 1000)
        with monkeypatch.context() as patch:
            patch.setattr("odeem_tasks.schedules.ANSWER", 0.7)
            with pytest.raises(UnknownCommitResultError):
                await one._scheduler.look_once()
        assert middle.lost
        middle.times = 0
        await one._scheduler.look_once()
    [task] = await records(queue)
    stored = await record(queue)
    assert (task.scheduled, stored.task, stored.next) == (date, task.id, date + HOUR)


async def test_goes_on_after_losing_answers(queue: OdeemContext) -> None:
    async with _behind_proxy(queue) as (middle, context):
        one = worker(context)
        seen: dict[Any, set[tuple[ObjectId, int]]] = {}

        @one.handles(Note)
        async def note(task: Note, run: Run) -> None:
            seen.setdefault(run.scheduled, set()).add((run.id, run.attempt))

        one.schedule("s", Note(text="a"), often)
        running = asyncio.create_task(one.run())
        await until(lambda: len(seen) >= 1)
        middle.drop(lambda request: b"commitTransaction" in request, 5)
        await until(lambda: middle.lost == 5 or running.done())
        before = len(seen)
        await until(lambda: len(seen) >= before + 2 or running.done())
        one.stop()
        await running
    # A task may run again, as any other, but there is only one for each date.
    assert all(len({id for id, _ in runs}) == 1 for runs in seen.values()), seen


async def test_finishing_while_the_next_one_is_decided(queue: OdeemContext) -> None:
    """Whoever wins, there is never more than one unfinished, nor one without a record."""
    one = scheduled(queue)
    await look(one)
    outcomes: Counter[str] = Counter()
    for turn in range(25):
        await queue.database.odeem_tasks.delete_many({})
        previous = await Note(text="a").enqueue(using=queue)
        date = await make_due(queue, timedelta(0))
        await queue.database.odeem_schedules.update_one({}, {"$set": {"task": previous.id}})

        async def end(id: ObjectId = previous.id, wait: float = turn / 5000) -> None:
            await asyncio.sleep(wait)
            assert await cancel(id, using=queue)

        await asyncio.gather(one._scheduler.look_once(), end())
        stored = await record(queue)
        assert stored.last is not None and stored.last.scheduled == date
        outcomes[stored.last.outcome] += 1
        assert len(await records(queue)) == (stored.last.outcome == "enqueued")
    assert set(outcomes) <= {"enqueued", "overlap"}


async def test_a_calendar_that_fails_stops_only_its_schedule(
    queue: OdeemContext, caplog: pytest.LogCaptureFixture
) -> None:
    broken = False

    def fragile(after: datetime) -> datetime:
        if broken:
            raise ValueError("secret")
        return often(after)

    seen: list[str] = []
    one = worker(queue)

    @one.handles(Note)
    async def note(task: Note, run: Run) -> None:
        seen.append(task.text)

    one.schedule("fragile", Note(text="fragile"), fragile)
    one.schedule("s", Note(text="a"), often)
    running = asyncio.create_task(one.run())
    await until(lambda: "fragile" in seen)
    broken = True
    await until(lambda: "fragile: The calendar raised ValueError" in caplog.text)
    before = seen.count("a")
    await until(lambda: seen.count("a") >= before + 2)
    one.stop()
    await running
    assert "secret" not in caplog.text
    stored = await ScheduleRecord.find().where(ScheduleRecord.id.eq("fragile")).one(using=queue)
    assert stored.next < await now_of(queue)  # It did not move.

    with pytest.raises(CalendarError, match="new: "):
        fresh = scheduled(queue, often, version=9)
        fresh.schedule("new", Note(text="a"), fragile)
        await fresh.run()


async def test_what_is_stored_cannot_be_read(
    queue: OdeemContext, caplog: pytest.LogCaptureFixture
) -> None:
    await queue.database.odeem_schedules.insert_one({"_id": "s", "version": 1, "next": "soon"})
    with pytest.raises(WorkerConfigurationError, match="s: what is stored"):
        await scheduled(queue).run()


async def test_stops_without_waiting(queue: OdeemContext) -> None:
    one = scheduled(queue)
    running = asyncio.create_task(one.run())
    await until(lambda: queue.database.odeem_schedules.count_documents({}))
    await asyncio.sleep(0.1)
    one.stop()
    async with asyncio.timeout(1):
        await running
    assert not one._scheduler._following


async def test_needs_a_replica_set(standalone: OdeemContext) -> None:
    async with strict(standalone) as alone:
        await create_indexes(alone)
        with pytest.raises(WorkerConfigurationError, match="replica set"):
            await scheduled(alone).run(until_idle=True)
        plain = worker(alone)
        plain.handles(Note)(_nothing)
        await Note(text="a").enqueue(using=alone)
        await plain.run(until_idle=True)  # Without schedules it is not needed.
        assert await TaskRecord.find().count(using=alone) == 0


async def test_without_schedules_nothing_is_stored(queue: OdeemContext) -> None:
    plain = worker(queue)
    plain.handles(Note)(_nothing)
    await plain.run(until_idle=True)
    assert "odeem_schedules" not in await queue.database.list_collection_names()


# Declaration


def _declare(one: Worker, **options: Any) -> None:
    arguments = {"name": "s", "task": Note(text="a"), "calendar": hourly, **options}
    one.schedule(**arguments)


@pytest.mark.parametrize(
    "options",
    [
        {"name": ""},
        {"name": "a" * 101},
        {"version": 0},
        {"version": True},
        {"version": 2**31},
        {"late": timedelta(seconds=59)},
        {"late": timedelta(days=400)},
        {"calendar": "0 3 * * *"},
        {"task": Note(text="a" * 1_000_001)},
    ],
)
async def test_invalid_declarations(db: OdeemContext, options: Any) -> None:
    with pytest.raises(InvalidTaskError):
        _declare(Worker(db), **options)


async def test_repeated_or_not_handled(db: OdeemContext) -> None:
    one = Worker(db)
    _declare(one)
    with pytest.raises(InvalidTaskError, match="already has that schedule"):
        _declare(one)
    one.handles(Other)(_nothing)
    with pytest.raises(InvalidTaskError, match="does not handle note"):
        await one.run()


def test_definition_covers_everything() -> None:
    def definition(kind: str, data: Any, calendar: Calendar, late: timedelta | None) -> str:
        return Schedule("s", kind, data, calendar, 1, late).definition

    base = ("a", {"x": 1}, hourly, None)
    others = [
        ("b", {"x": 1}, hourly, None),
        ("a", {"x": 2}, hourly, None),
        ("a", {"x": 1}, every(MINUTE), None),
        ("a", {"x": 1}, hourly, HOUR),
    ]
    assert definition(*base) == definition(*base)
    assert len({definition(*o) for o in (base, *others)}) == 5
