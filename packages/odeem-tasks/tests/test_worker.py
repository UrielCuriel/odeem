import asyncio
import os
import signal
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from faults import proxy
from kinds import (
    SECOND,
    SOON,
    Note,
    Order,
    Other,
    SendReceipt,
    create_indexes,
    no_wait,
    records,
    strict,
    until,
    worker,
)
from odeem import OdeemContext, Ref, transaction
from odeem.errors import TransactionError, UnsupportedTransactionError
from odeem_tasks import (
    InvalidTaskError,
    Run,
    TaskIndexError,
    TaskLostError,
    TaskRecord,
    Worker,
    WorkerConfigurationError,
    cancel,
    retry,
    task_counts,
)
from odeem_tasks.runs import Queue


async def test_runs_and_deletes(queue: OdeemContext) -> None:
    seen: list[Any] = []
    main = worker(queue)

    @main.handles(SendReceipt)
    async def send(task: SendReceipt, run: Run) -> None:
        seen.append((task, run.attempt, run.attempts))
        await Order.insert(Order(id="o1", total=task.amount))  # It has a context.

    task = SendReceipt(order=Ref(Order, "o1"), amount=Decimal("2.5"))
    await task.enqueue(using=queue)
    await Other().enqueue(using=queue)
    await main.run(until_idle=True)
    assert seen == [(task, 1, 5)]
    assert [r.kind for r in await records(queue)] == ["other"]  # It does not handle it.


async def test_delayed_and_in_order(queue: OdeemContext) -> None:
    seen: list[str] = []
    main = worker(queue, concurrency=1)

    @main.handles(Note)
    async def note(task: Note, run: Run) -> None:
        seen.append(task.text)

    now = datetime.now(UTC)
    for text, seconds in (("b", -5), ("later", 3600), ("a", -9), ("c", -1)):
        await Note(text=text).enqueue(at=now + timedelta(seconds=seconds), using=queue)
    await main.run(until_idle=True)
    assert seen == ["a", "b", "c"]


async def test_many_workers_do_not_repeat(queue: OdeemContext) -> None:
    seen: list[str] = []
    workers = [worker(queue, concurrency=n) for n in (1, 3, 10, 10)]
    for one in workers:

        @one.handles(Note)
        async def note(task: Note, run: Run) -> None:
            assert run.attempt == 1
            seen.append(task.text)

    async with queue:
        await asyncio.gather(*(Note(text=str(n)).enqueue() for n in range(300)))
    await asyncio.gather(*(one.run(until_idle=True) for one in workers))
    assert sorted(seen, key=int) == [str(n) for n in range(300)]
    assert await records(queue) == []


async def test_retries_and_fails(queue: OdeemContext, caplog: pytest.LogCaptureFixture) -> None:
    reported: list[tuple[str, int]] = []

    async def on_error(error: Exception, run: Run) -> None:
        reported.append((str(error), run.attempt))

    main = worker(queue, on_error=on_error)

    @main.handles(Note, attempts=3, backoff=no_wait)
    async def note(task: Note, run: Run) -> None:
        raise ValueError("secret")

    await Note(text="a").enqueue(using=queue)
    await main.run(until_idle=True)
    [record] = await records(queue)
    assert (record.attempt, record.error, record.due, record.token) == (3, "ValueError", None, None)
    assert record.failed is not None and record.expires is None
    assert reported == [("secret", 1), ("secret", 2), ("secret", 3)]
    assert "ValueError" in caplog.text and "secret" not in caplog.text


async def test_waits_between_attempts(queue: OdeemContext) -> None:
    main = worker(queue)
    main.handles(Note)(_raise)
    await Note(text="a").enqueue(using=queue)
    await main.run(until_idle=True)
    [record] = await records(queue)
    assert record.due is not None and record.attempt == 1
    assert 5 < (record.due - datetime.now(UTC)).total_seconds() < 14


async def _raise(task: Any, run: Run) -> None:
    raise ValueError


@pytest.mark.parametrize("data", [{"text": 3}, {}, None, "text"])
async def test_unreadable_data(queue: OdeemContext, data: Any) -> None:
    main = worker(queue)

    @main.handles(Note, attempts=1)
    async def note(task: Note, run: Run) -> None:
        raise AssertionError

    await queue.database.odeem_tasks.insert_one(
        {"kind": "note", "data": data, "due": datetime.now(UTC), "attempt": 0}
    )
    await main.run(until_idle=True)
    stored = await queue.database.odeem_tasks.find_one({})
    assert stored is not None and "failed" in stored
    assert stored["error"] in ("ValidationError", "InvalidTaskError")


async def test_keep(queue: OdeemContext) -> None:
    main = worker(queue)
    count = 0

    @main.handles(Note, keep=timedelta(days=7))
    async def note(task: Note, run: Run) -> None:
        nonlocal count
        count += 1
        if task.text == "transaction":
            async with run.finish():
                pass

    async with queue:
        first = await Note(text="plain").enqueue(key="k")
        await main.run(until_idle=True)
        assert not (await Note(text="plain").enqueue(key="k", id=first.id)).created
        assert (await Note(text="transaction").enqueue(key="k")).created
        await main.run(until_idle=True)
    kept = await records(queue)
    assert count == len(kept) == 2
    for record in kept:
        assert record.expires is not None and record.due is record.token is record.failed is None
        assert 6 < (record.expires - datetime.now(UTC)).total_seconds() / 86400 < 7.01
    assert await task_counts(using=queue) == {}


async def test_finish_is_one_transaction(queue: OdeemContext) -> None:
    main = worker(queue)

    @main.handles(Note, attempts=2, backoff=no_wait)
    async def note(task: Note, run: Run) -> None:
        async with run.finish():
            await Order.insert(Order(id=f"attempt {run.attempt}", total=Decimal(1)))
            if run.attempt == 1:
                raise ValueError
        with pytest.raises(InvalidTaskError, match="once"):
            async with run.finish():
                pass
        raise ValueError  # It has already finished.

    await Note(text="a").enqueue(using=queue)
    await main.run(until_idle=True)
    assert [o.id for o in await Order.find().to_list(using=queue)] == ["attempt 2"]
    assert await records(queue) == []


async def test_an_aborted_finish_is_a_failure_even_if_it_is_caught(queue: OdeemContext) -> None:
    main = worker(queue)

    @main.handles(Note, attempts=1)
    async def note(task: Note, run: Run) -> None:
        try:
            async with run.finish():
                raise KeyError
        except KeyError:
            pass

    await Note(text="a").enqueue(using=queue)
    await main.run(until_idle=True)
    assert [r.error for r in await records(queue)] == ["KeyError"]


async def test_finish_outside_what_it_allows(queue: OdeemContext, standalone: OdeemContext) -> None:
    errors: list[type[BaseException]] = []

    async def note(task: Note, run: Run) -> None:
        try:
            if task.text == "nested":
                async with transaction(), run.finish():
                    pass
            async with run.finish():
                pass
        except TransactionError as error:
            errors.append(type(error))
            raise

    main = worker(queue)
    main.handles(Note, attempts=1)(note)
    await Note(text="nested").enqueue(using=queue)
    await main.run(until_idle=True)
    async with strict(standalone) as alone:
        await create_indexes(alone)
        other = worker(alone)
        other.handles(Note, attempts=1)(note)
        await Note(text="a").enqueue(using=alone)
        await other.run(until_idle=True)
        assert [r.error for r in await records(alone)] == ["UnsupportedTransactionError"]
    assert errors == [TransactionError, UnsupportedTransactionError]


async def test_is_renewed_and_finished_by_its_owner(queue: OdeemContext) -> None:
    runs: list[int] = []

    async def note(task: Note, run: Run) -> None:
        runs.append(run.attempt)
        await asyncio.sleep(2.5)  # The lease is one second.
        async with run.finish():
            await asyncio.sleep(1.5)  # Not renewed, and nobody else can take it.

    pair = [worker(queue), worker(queue)]
    for one in pair:
        one.handles(Note)(note)
    await Note(text="a").enqueue(using=queue)
    running = [asyncio.create_task(one.run()) for one in pair]
    await until(lambda: _empty(queue))
    await asyncio.sleep(0.2)
    for one in pair:
        one.stop()
    await asyncio.gather(*running)
    assert runs == [1]


async def _empty(context: OdeemContext) -> bool:
    return await TaskRecord.find().count(using=context) == 0


async def test_a_stalled_worker_loses_its_task(
    queue: OdeemContext, caplog: pytest.LogCaptureFixture
) -> None:
    lost: list[str] = []
    slow, fast = worker(queue), worker(queue)

    @slow.handles(Note)
    async def block(task: Note, run: Run) -> None:
        time.sleep(1.3)  # noqa: ASYNC251 - it blocks the event loop, and cannot renew.
        rival = await Queue(queue, SECOND * 30).take({"note": 5}, 1, 5)
        assert rival.documents[0]["attempt"] == 2
        try:
            async with run.finish():
                raise AssertionError
        except TaskLostError:
            lost.append("finish")
            raise

    await Note(text="a").enqueue(using=queue)
    await slow.run(until_idle=True)
    [record] = await records(queue)
    assert lost == ["finish"] and record.attempt == 2 and record.token  # That of the rival.
    assert "taken by another" in caplog.text
    fast.handles(Note)(_raise)
    await fast.run(until_idle=True)
    assert (await records(queue))[0].token == record.token


async def test_cancel_stops_a_running_handler(queue: OdeemContext) -> None:
    ended: list[str] = []
    started = asyncio.Event()
    main = worker(queue)

    @main.handles(Note)
    async def note(task: Note, run: Run) -> None:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            ended.append("cancelled")
            raise

    answer = await Note(text="a").enqueue(using=queue)
    running = asyncio.create_task(main.run(until_idle=True))
    await started.wait()
    assert await cancel(answer.id, using=queue)
    await asyncio.wait_for(running, 3)
    assert ended == ["cancelled"] and await records(queue) == []


async def test_cancel_against_finish(queue: OdeemContext) -> None:
    """Only one of them wins, and the effect is there only if finishing did."""
    main = worker(queue)

    @main.handles(Note)
    async def note(task: Note, run: Run) -> None:
        async with run.finish():
            await Order.insert(Order(id=str(run.id), total=Decimal(1)))

    ids = [(await Note(text="a").enqueue(using=queue)).id for _ in range(40)]
    running = asyncio.create_task(main.run(until_idle=True))
    cancelled = set()
    for id in reversed(ids):
        if await cancel(id, using=queue):
            cancelled.add(str(id))
    await running
    done = {o.id for o in await Order.find().to_list(using=queue)}
    assert done | cancelled == {str(i) for i in ids} and not done & cancelled


async def test_timeout(queue: OdeemContext) -> None:
    main = worker(queue)

    @main.handles(Note, attempts=1, timeout=SOON)
    async def note(task: Note, run: Run) -> None:
        await asyncio.sleep(30)

    await Note(text="a").enqueue(using=queue)
    await main.run(until_idle=True)
    assert [r.error for r in await records(queue)] == ["TimeoutError"]


@pytest.mark.parametrize("attempts", [1, 2])
async def test_stop_cancels_and_puts_back(queue: OdeemContext, attempts: int) -> None:
    main = worker(queue, grace=SOON)
    started = asyncio.Event()

    @main.handles(Note, attempts=attempts)
    async def note(task: Note, run: Run) -> None:
        started.set()
        await asyncio.sleep(30)

    await Note(text="a").enqueue(using=queue)
    running = asyncio.create_task(main.run())
    await started.wait()
    main.stop()
    await asyncio.wait_for(running, 3)
    [record] = await records(queue)
    assert record.token is None and record.error == "CancelledError"
    if attempts == 1:
        assert record.failed is not None
    else:
        assert record.due is not None and record.due <= datetime.now(UTC) + SECOND


async def test_stop_waits_and_keeps_renewing(queue: OdeemContext) -> None:
    main = worker(queue)
    started = asyncio.Event()

    @main.handles(Note)
    async def note(task: Note, run: Run) -> None:
        started.set()
        await asyncio.sleep(1.6)
        assert (await Queue(queue, SECOND).take({"note": 5}, 1, 5)).seen == 0

    await Note(text="a").enqueue(using=queue)
    running = asyncio.create_task(main.run())
    await started.wait()
    main.stop()
    await running
    assert await records(queue) == []


async def test_a_handler_that_ignores_cancellation(
    queue: OdeemContext, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("odeem_tasks.worker._CANCELLING", 0.2)
    main = worker(queue, grace=SOON)
    started, end = asyncio.Event(), asyncio.Event()

    @main.handles(Note)
    async def note(task: Note, run: Run) -> None:
        started.set()
        while not end.is_set():
            try:
                await end.wait()
            except asyncio.CancelledError:
                pass

    await Note(text="a").enqueue(using=queue)
    running = asyncio.create_task(main.run())
    await started.wait()
    main.stop()
    await asyncio.wait_for(running, 3)
    [record] = await records(queue)
    assert record.token is not None  # It is not given to another while this one goes on.
    assert "ignored being cancelled" in caplog.text
    await asyncio.sleep(1.2)
    assert (await Queue(queue, SECOND).take({"note": 5}, 1, 5)).documents  # But it expires.
    end.set()
    await asyncio.sleep(0.05)


@pytest.mark.parametrize("how", ["fails", "hangs"])
async def test_on_error_cannot_stop_the_worker(
    queue: OdeemContext,
    how: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("odeem_tasks.worker._CALLBACK", 0.1)

    async def on_error(error: Exception, run: Run) -> None:
        if how == "hangs":
            await asyncio.sleep(30)
        raise KeyError("secret")

    main = worker(queue, on_error=on_error)
    main.handles(Note, attempts=1)(_raise)
    for text in "ab":
        await Note(text=text).enqueue(using=queue)
    await main.run(until_idle=True)
    assert [r.error for r in await records(queue)] == ["ValueError"] * 2
    assert "on_error=" in caplog.text and "secret" not in caplog.text


async def test_workers_with_different_attempts(queue: OdeemContext) -> None:
    old, new = worker(queue), worker(queue)
    old.handles(Note, attempts=1)(_raise)
    new.handles(Note, attempts=3, backoff=no_wait)(_raise)
    answer = await Note(text="a").enqueue(using=queue)
    await queue.database.odeem_tasks.update_one({}, {"$set": {"attempt": 1}})
    await old.run(until_idle=True)  # It is over for this one, without running it.
    [record] = await records(queue)
    assert (record.attempt, record.error) == (1, "WorkerLost") and record.failed
    assert await retry(answer.id, using=queue)
    await new.run(until_idle=True)
    assert (await records(queue))[0].attempt == 3


# ----------------------------------------------------------------------------- processes


async def _victim(queue: OdeemContext, moment: str, attempts: int) -> asyncio.subprocess.Process:
    host, port = await queue.database.client.address  # type: ignore[misc]
    return await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("victim.py")),
        f"mongodb://{host}:{port}/?directConnection=true",
        queue.database.name,
        moment,
        str(attempts),
        stdout=asyncio.subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parent)},
    )


@pytest.mark.parametrize("attempts", [1, 2])
@pytest.mark.parametrize("moment", ["before", "during", "after"])
async def test_killed_processes(queue: OdeemContext, moment: str, attempts: int) -> None:
    await Note(text="a").enqueue(using=queue)
    for _ in range(attempts):
        process = await _victim(queue, moment, attempts)
        assert await process.wait() == -signal.SIGKILL
    counts = (await task_counts(using=queue))["note"]
    assert counts.running + counts.abandoned == 1 and counts.failed == 0
    await asyncio.sleep(1)

    main = worker(queue)
    main.handles(Note, attempts=attempts)(_raise)
    await main.run(until_idle=True)
    [record] = await records(queue)
    assert (record.attempt, record.error) == (attempts, "WorkerLost") and record.failed
    started = await queue.database.calls.count_documents({})
    assert started == (0 if moment == "before" else attempts)


async def test_sigterm(queue: OdeemContext) -> None:
    await Note(text="a").enqueue(using=queue)
    process = await _victim(queue, "blocked", 2)
    assert process.stdout is not None
    assert await process.stdout.readline() == b"ready\n"
    process.terminate()
    assert await process.stdout.readline() == b"stopped\n"
    assert await process.wait() == 0
    [record] = await records(queue)
    assert record.token is None and record.due is not None and record.attempt == 1


# ------------------------------------------------------------------------- lost answers


@pytest.mark.parametrize("times", [1, 2, 50])
async def test_lost_commit(
    queue: OdeemContext, times: int, caplog: pytest.LogCaptureFixture
) -> None:
    """The commit was applied, but the worker may not know: the effect is there once."""
    host, port = await queue.database.client.address  # type: ignore[misc]
    async with proxy(host, port) as middle, strict(queue, middle.url) as far:
        main = worker(far)

        @main.handles(Note, backoff=no_wait)
        async def note(task: Note, run: Run) -> None:
            async with run.finish():
                await Order.insert(Order(id=str(run.attempt), total=Decimal(1)))
                middle.drop(lambda command: b"commitTransaction" in command, times)

        await Note(text="a").enqueue(using=queue)
        await main.run(until_idle=True)
        assert middle.lost >= 1
    assert [o.id for o in await Order.find().to_list(using=queue)] == ["1"]
    assert await records(queue) == []
    if times == 50:
        assert "unknown outcome" in caplog.text


def _renewal(command: bytes) -> bool:
    return b"$$NOW" in command and not any(t in command for t in (b"$unset", b"$switch", b"$expr"))


@pytest.mark.parametrize(
    ("write", "lose"),
    [
        ("take", lambda command: b"$switch" in command),
        ("finish", lambda command: b"\x02delete\x00" in command),
        ("put back", lambda command: b"\x06\x00\x00\x00token\x00" in command),
        ("renew", _renewal),
        ("fail", lambda command: b"$set" in command and b"failed\x00" in command[-200:]),
    ],
)
async def test_lost_answers_of_the_queue(
    queue: OdeemContext, write: str, lose: Callable[[bytes], bool]
) -> None:
    """Every task ends in spite of them."""
    host, port = await queue.database.client.address  # type: ignore[misc]
    async with proxy(host, port) as middle, strict(queue, middle.url) as far:
        main = worker(far, concurrency=2)

        @main.handles(Note, attempts=1 if write == "fail" else 5, backoff=no_wait)
        async def note(task: Note, run: Run) -> None:
            if task.text == "fails" and run.attempt == 1:
                raise ValueError
            await asyncio.sleep(0.5)

        for name in ("fails", "works"):
            await Note(text=name).enqueue(using=queue)
        middle.drop(lose, 3)
        running = asyncio.create_task(main.run())

        async def ended() -> bool:
            counts = await task_counts(using=queue)
            return all(c.waiting + c.running + c.abandoned == 0 for c in counts.values())

        await until(ended)
        main.stop()
        await running
        assert middle.lost
    assert [r.error for r in await records(queue)] == (["ValueError"] if write == "fail" else [])


async def test_without_a_database(
    queue: OdeemContext, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """It keeps trying while MongoDB is away, and can be stopped."""
    monkeypatch.setattr("odeem_tasks.worker._CANCELLING", 0.5)
    host, port = await queue.database.client.address  # type: ignore[misc]
    options = {"serverSelectionTimeoutMS": 200}
    async with proxy(host, port) as middle, strict(queue, middle.url, **options) as far:
        seen: list[str] = []
        main = worker(far, grace=SOON)

        @main.handles(Note)
        async def note(task: Note, run: Run) -> None:
            seen.append(task.text)
            if task.text == "b":
                middle.down = True
                await asyncio.sleep(30)

        running = asyncio.create_task(main.run())
        await asyncio.sleep(0.2)
        middle.down = True
        await asyncio.sleep(0.5)
        await Note(text="a").enqueue(using=queue)
        middle.down = False
        await until(lambda: seen == ["a"])
        await Note(text="b").enqueue(using=queue)
        await until(lambda: seen == ["a", "b"])
        main.stop()
        await asyncio.wait_for(running, 4)
    assert "MongoDB did not answer" in caplog.text
    [record] = await records(queue)
    assert record.token is not None  # It could not be put back: it expires.


# ------------------------------------------------------------------------ configuration


async def test_the_client_must_be_explicit(queue: OdeemContext) -> None:
    url = f"mongodb://{':'.join(map(str, await queue.database.client.address))}"  # type: ignore
    for options, message in (
        ({"w": None}, "w=majority"),
        ({"w": 1}, "w=majority"),
        ({"readPreference": "secondaryPreferred"}, "primary"),
    ):
        async with strict(queue, url, **options) as weak:
            main = worker(weak)
            main.handles(Note)(_raise)
            with pytest.raises(WorkerConfigurationError, match=message):
                await main.run(until_idle=True)


async def test_the_indexes_must_exist(db: OdeemContext) -> None:
    async with strict(db) as context:
        main = worker(context)
        main.handles(Note)(_raise)
        with pytest.raises(TaskIndexError, match=r"kind_1_due_1 \(missing\), active_key"):
            await main.run(until_idle=True)
        assert await context.database.list_collection_names() == []


async def test_options_of_a_worker() -> None:
    from pymongo import AsyncMongoClient

    client: AsyncMongoClient = AsyncMongoClient(connect=False)
    context = OdeemContext(client.test)
    for options in ({"concurrency": 0}, {"poll": timedelta(0)}, {"lease": SOON}):
        with pytest.raises(InvalidTaskError):
            Worker(context, **options)  # type: ignore[arg-type]
    main = Worker(context)
    for options in ({"attempts": 0}, {"timeout": timedelta(0)}, {"keep": -SECOND}):
        with pytest.raises(InvalidTaskError):
            main.handles(Note, **options)  # type: ignore[arg-type]
    with pytest.raises(InvalidTaskError, match="handles no task"):
        await main.run()
    main.handles(Note)(_raise)
    with pytest.raises(InvalidTaskError, match="already has"):
        main.handles(Note)(_raise)
    await client.close()
