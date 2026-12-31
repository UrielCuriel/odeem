import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from bson import ObjectId
from faults import proxy
from kinds import Note, Order, Other, SendReceipt, create_indexes, records, strict, worker
from odeem import Attr, OdeemContext, Ref, declared_indexes, transaction
from odeem.errors import NoActiveContextError
from odeem_tasks import (
    InvalidTaskError,
    Run,
    Task,
    TaskConflictError,
    TaskCounts,
    TaskIndexError,
    TaskRecord,
    cancel,
    retry,
    task_counts,
)
from odeem_tasks.tasks import load_task
from pydantic import Field
from pymongo.errors import AutoReconnect, DuplicateKeyError

LATER = timedelta(hours=1)


def test_declaration() -> None:
    with pytest.raises(InvalidTaskError, match="1 to 100"):

        class Empty(Task, kind=""): ...

    assert [spec.name for spec in declared_indexes(TaskRecord)] == [
        "kind_1_due_1",
        "active_key",
        "expires_1",
    ]


async def test_a_subclass_does_not_inherit_the_kind(queue: OdeemContext) -> None:
    class Shared(Task):
        text: Attr[str]

    class Child(Note):
        pass

    for task in (Shared(text="a"), Child(text="a")):
        with pytest.raises(InvalidTaskError, match="has no kind"):
            await task.enqueue(using=queue)


async def test_needs_a_context() -> None:
    with pytest.raises(NoActiveContextError):
        await Note(text="a").enqueue()


async def test_is_stored_with_its_data(queue: OdeemContext) -> None:
    task = SendReceipt(order=Ref(Order, "o1"), amount=Decimal("1.50"))
    answer = await task.enqueue(using=queue)
    [record] = await records(queue)
    assert answer.created and record.id == answer.id
    assert (record.kind, record.attempt, record.token) == ("send_receipt", 0, None)
    assert record.data == {"order": "o1", "amount": Decimal("1.50")}


async def test_follows_its_transaction(queue: OdeemContext) -> None:
    async with queue:
        with pytest.raises(ZeroDivisionError):
            async with transaction():
                await Order.insert(Order(id="o1", total=Decimal(1)))
                await Note(text="a").enqueue(key="k")
                _ = 1 / 0
        assert await records(queue) == []
        async with transaction():
            await Note(text="a").enqueue(key="k")
            # Inside, a repeated key does not abort it.
            assert not (await Note(text="b").enqueue(key="k")).created
            await Order.insert(Order(id="o1", total=Decimal(1)))
        assert len(await records(queue)) == 1
        assert await Order.find().count() == 1


async def test_options_are_checked(queue: OdeemContext) -> None:
    now = datetime.now(UTC)
    wrong = [
        ({"at": now, "after": LATER}, "not both"),
        ({"at": datetime(2030, 1, 1)}, "time zone"),
        ({"at": datetime(1969, 1, 1, tzinfo=UTC)}, "1970"),
        ({"after": -LATER}, "negative"),
        ({"key": ""}, "1 to 512"),
        ({"key": "é" * 257}, "1 to 512"),
    ]
    for options, message in wrong:
        with pytest.raises(InvalidTaskError, match=message):
            await Note(text="a").enqueue(using=queue, **options)  # type: ignore[arg-type]
    with pytest.raises(InvalidTaskError, match="refer to it") as caught:
        await Note(text="x" * 1_000_001).enqueue(using=queue)
    assert "xxx" not in str(caught.value)
    changed = Note(text="a")
    changed.__dict__["text"] = 3
    with pytest.raises(ValueError):
        await changed.enqueue(using=queue)
    assert await records(queue) == []


async def test_a_key_is_active_until_the_task_ends(queue: OdeemContext) -> None:
    first = await Note(text="a").enqueue(key="k", using=queue)
    second = await Note(text="b").enqueue(key="k", using=queue)
    assert (first.created, second.created) == (True, False) and first.id == second.id
    assert (await Other().enqueue(key="k", using=queue)).created
    assert (await records(queue))[0].data == {"text": "a"}
    assert await cancel(first.id, using=queue)
    assert not await cancel(first.id, using=queue)
    assert (await Note(text="b").enqueue(key="k", using=queue)).created


async def test_simultaneous_calls_with_a_key(queue: OdeemContext) -> None:
    calls = [Note(text=str(n)).enqueue(key="k", using=queue) for n in range(100)]
    answers = await asyncio.gather(*calls)
    assert sum(a.created for a in answers) == 1
    assert {a.id for a in answers} == {(await records(queue))[0].id}


async def test_simultaneous_calls_while_the_key_is_released(queue: OdeemContext) -> None:
    """The identity is always that of a task that was there, never one that is made up."""
    created: set[ObjectId] = set()
    answers: list[ObjectId] = []

    async def enqueue() -> None:
        for _ in range(30):
            answer = await Note(text="a").enqueue(key="k", using=queue)
            answers.append(answer.id)
            if answer.created:
                created.add(answer.id)
                await cancel(answer.id, using=queue)

    await asyncio.gather(*(enqueue() for _ in range(10)))
    assert set(answers) == created


async def test_an_identity_can_be_repeated(queue: OdeemContext) -> None:
    for key in (None, "k"):
        id = ObjectId()
        for created in (True, False):
            answer = await Note(text="a").enqueue(id=id, key=key, using=queue)
            assert (answer.id, answer.created) == (id, created)
        with pytest.raises(TaskConflictError):
            await Note(text="b").enqueue(id=id, key=key, using=queue)
        with pytest.raises(TaskConflictError):
            await Other(text="a").enqueue(id=id, key=key, using=queue)
    with pytest.raises(TaskConflictError):
        await Note(text="a").enqueue(id=id, key="another", using=queue)


async def test_a_lost_answer_can_be_repeated(queue: OdeemContext) -> None:
    host, port = await queue.database.client.address  # type: ignore[misc]
    async with proxy(host, port) as middle, strict(queue, middle.url) as far:
        await far.database.command("ping")
        id = ObjectId()
        middle.drop(
            lambda command: b"odeem_tasks" in command, 2
        )  # Also that of the driver's own retry.
        with pytest.raises(AutoReconnect):
            await Note(text="a").enqueue(id=id, using=far)
        answer = await Note(text="a").enqueue(id=id, using=far)
        assert (answer.id, answer.created) == (id, False)
    assert len(await records(queue)) == 1


async def test_a_key_needs_its_index(db: OdeemContext) -> None:
    async with db:
        await Note(text="a").enqueue()
        for attempt in (Note(text="a").enqueue(key="k"), Note(text="b").enqueue(key="k")):
            with pytest.raises(TaskIndexError, match=r"active_key \(missing\)"):
                await attempt
        name = "active_key"
        await db.database.odeem_tasks.create_index([("kind", 1), ("key", 1)], name=name)
        with pytest.raises(TaskIndexError, match=r"active_key \(different\)"):
            await Note(text="a").enqueue(key="k")
        await db.database.odeem_tasks.drop_index(name)
        await create_indexes(db)
        async with transaction():
            assert (await Note(text="a").enqueue(key="k")).created


async def test_the_index_ignores_what_is_not_active(queue: OdeemContext) -> None:
    now = datetime.now(UTC)
    others = [{"key": "k"}, {"key": "k", "due": None}, {"key": "k", "failed": now}]
    others += [{"key": "k", "expires": now + LATER}, {"key": None, "due": now}, {"due": now}]
    await queue.database.odeem_tasks.insert_many([{"kind": "note", **o} for o in others * 2])
    assert (await Note(text="a").enqueue(key="k", using=queue)).created
    with pytest.raises(DuplicateKeyError):
        await queue.database.odeem_tasks.insert_one({"kind": "note", "key": "k", "due": now})


async def test_retry_and_counts(queue: OdeemContext) -> None:
    failing = worker(queue)

    @failing.handles(Note, attempts=1)
    async def note(task: Note, run: Run) -> None:
        raise ValueError(task.text)

    async with queue:
        failed = await Note(text="a").enqueue(key="k")
        await failing.run(until_idle=True)
        newer = await Note(text="b").enqueue(key="k", after=LATER)
        await Other().enqueue()
        counts = await task_counts()
        assert counts["note"] == TaskCounts(1, 0, 0, 1, counts["note"].oldest_due)
        assert counts["other"].waiting == 1  # Nobody handles it.

        with pytest.raises(TaskConflictError) as caught:
            await retry(failed.id)
        assert "'k'" not in str(caught.value)
        assert not await retry(newer.id)  # It has not failed.
        assert not await cancel(failed.id)
        await cancel(newer.id)
        assert await retry(failed.id)
        [record] = await TaskRecord.find().where(TaskRecord.id.eq(failed.id)).to_list()
        assert (record.attempt, record.failed, record.error) == (0, None, None)


async def test_a_task_with_an_alias(queue: OdeemContext) -> None:
    class Aliased(Task, kind="aliased"):
        user_id: Attr[str] = Field(alias="userId")

    task = Aliased.model_validate({"userId": "ada"})
    await task.enqueue(using=queue)
    [record] = await records(queue)
    assert record.data == {"user_id": "ada"}
    assert load_task(Aliased, record.data) == task
