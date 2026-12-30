"""R3: scope, validity, tasks, transactions and cursors, against a real MongoDB."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from models import Note, NoteCreate, Tag
from odeem import OdeemContext, transaction
from odeem.context import _active
from odeem.errors import (
    ContextMismatchError,
    ExpiredContextError,
    NoActiveContextError,
    ScopeExitError,
    TransactionError,
    UnsupportedTransactionError,
)
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError


async def labels() -> list[str]:
    return [t.label for t in await Tag.find().sort(Tag.id.asc()).to_list()]


async def seed(db: OdeemContext, *ids: str) -> None:
    async with db:
        for key in ids:
            await Tag.insert(Tag(id=key, label=key))


# ----------------------------------------------------------- resolution and restoration


async def test_without_context_fails_before_touching_the_driver() -> None:
    query = Tag.find().where(Tag.id.eq("a"))
    assert query.compile().filter == {"_id": {"$eq": "a"}}
    with pytest.raises(NoActiveContextError):
        await query.to_list()
    with pytest.raises(NoActiveContextError):
        await query.count()
    with pytest.raises(NoActiveContextError):
        await Tag.insert(Tag(id="a", label="a"))
    with pytest.raises(NoActiveContextError):
        await Tag.update().where(Tag.id.eq("a")).set(Tag.label, "b").one()
    with pytest.raises(NoActiveContextError):
        await query.explain()
    with pytest.raises(NoActiveContextError):
        await Tag.delete().where(Tag.id.eq("a")).one()
    with pytest.raises(NoActiveContextError):
        async with query.stream():
            pass
    with pytest.raises(NoActiveContextError):
        async with transaction():
            pass


async def test_query_built_in_one_scope_runs_in_the_executing_one(
    db: OdeemContext, db_b: OdeemContext
) -> None:
    await seed(db, "a")
    await seed(db_b, "b")
    async with db:
        query = Tag.find()
        assert await labels() == ["a"]
        async with db_b:
            assert [t.id for t in await query.to_list()] == ["b"]
        assert [t.id for t in await query.to_list()] == ["a"]


async def test_scope_is_restored_after_error_and_cancellation(
    db: OdeemContext, db_b: OdeemContext
) -> None:
    async with db:
        outer = _active.get()
        with pytest.raises(RuntimeError):
            async with db_b:
                raise RuntimeError
        assert _active.get() is outer

        async def cancelled() -> object:
            before = _active.get()
            try:
                async with db_b:
                    await asyncio.sleep(10)
            except asyncio.CancelledError:
                return _active.get() is before
            return None

        task = asyncio.create_task(cancelled())
        await asyncio.sleep(0)
        task.cancel()
        assert await task is True
    assert _active.get() is None


async def test_same_context_in_concurrent_tasks_and_nested(
    db: OdeemContext, db_b: OdeemContext
) -> None:
    await seed(db, "a")
    await seed(db_b, "b")

    async def work(context: OdeemContext, delay: float) -> list[str]:
        async with context:
            await asyncio.sleep(delay)
            async with context:
                await labels()
            return await labels()

    jobs = [work(db if i % 2 == 0 else db_b, 0.001 * (i % 5)) for i in range(20)]
    assert await asyncio.gather(*jobs) == [["a"], ["b"]] * 10


# ------------------------------------------------------------ tareas hijas


async def test_child_task_works_inside_and_expires_outside(db: OdeemContext) -> None:
    await seed(db, "a")
    gate = asyncio.Event()

    async def late() -> list[str]:
        await gate.wait()
        return await labels()

    async with db:
        async with asyncio.TaskGroup() as group:
            inside = group.create_task(labels())
        assert inside.result() == ["a"]
        task = asyncio.create_task(late())
        await asyncio.sleep(0)
    gate.set()
    with pytest.raises(ExpiredContextError):
        await task


async def test_expired_task_cannot_be_revived_with_using_but_can_open_its_own(
    db: OdeemContext,
) -> None:
    await seed(db, "a")
    gate = asyncio.Event()

    async def late() -> list[str]:
        await gate.wait()
        with pytest.raises(ExpiredContextError):
            await Tag.find().to_list(using=db)
        async with db:
            return await labels()

    async with db:
        task = asyncio.create_task(late())
        await asyncio.sleep(0)
    gate.set()
    assert await task == ["a"]


async def test_exit_waits_for_running_operations(db: OdeemContext) -> None:
    async with db:
        scope = _active.get()
        assert scope is not None
        task = asyncio.create_task(Tag.insert(Tag(id="slow", label="x")))
        while not scope._running:  # noqa: ASYNC110
            await asyncio.sleep(0)
    assert task.done() or not scope._running
    assert (await task).id == "slow"


# ------------------------------------------------------------ using


async def test_using(db: OdeemContext, db_b: OdeemContext) -> None:
    await Tag.insert(Tag(id="a", label="a"), using=db)
    assert len(await Tag.find().to_list(using=db)) == 1
    assert _active.get() is None
    async with db:
        assert await Tag.find().count(using=db) == 1
        with pytest.raises(ContextMismatchError):
            await Tag.find().to_list(using=db_b)


# ------------------------------------------------------------ transacciones


async def test_transaction_commits_and_rolls_back(db: OdeemContext) -> None:
    async with db:
        async with transaction():
            await Tag.insert(Tag(id="a", label="a"))
            assert await labels() == ["a"]
            assert await Tag.find().to_list(using=db)
        with pytest.raises(RuntimeError):
            async with transaction():
                await Tag.insert(Tag(id="b", label="b"))
                raise RuntimeError
        with pytest.raises(DuplicateKeyError):
            async with transaction():
                await Tag.insert(Tag(id="c", label="c"))
                await Tag.insert(Tag(id="a", label="again"))
        assert await labels() == ["a"]


async def test_transaction_aborts_on_cancellation(db: OdeemContext) -> None:
    async def work() -> None:
        async with db, transaction():
            await Tag.insert(Tag(id="a", label="a"))
            await asyncio.sleep(10)

    task = asyncio.create_task(work())
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with db:
        assert await labels() == []


async def test_transaction_belongs_to_its_task(db: OdeemContext, db_b: OdeemContext) -> None:
    async with db:
        with pytest.raises(TransactionError):
            async with transaction():
                await Tag.insert(Tag(id="a", label="a"))
                await asyncio.gather(Tag.insert(Tag(id="b", label="b")))
        async with transaction():
            async with asyncio.TaskGroup() as group:
                results = [group.create_task(_attempt()) for _ in range(3)]
            assert [r.result() for r in results] == ["rechazada"] * 3
            with pytest.raises(TransactionError):
                async with transaction():
                    pass
            with pytest.raises(TransactionError):
                async with db_b:
                    pass
            with pytest.raises(ContextMismatchError):
                await Tag.find().to_list(using=db_b)
        assert await labels() == []


async def _attempt() -> str:
    try:
        await labels()
    except TransactionError:
        return "rechazada"
    return "aceptada"


async def test_unsupported_topology_fails_before_writing(standalone: OdeemContext) -> None:
    async with standalone:
        reached = False
        with pytest.raises(UnsupportedTransactionError):
            async with transaction():
                reached = True
        assert not reached
        assert await labels() == []


# ------------------------------------------------------------ cursors and generators


async def test_stream_closes_early_and_does_not_migrate(
    db: OdeemContext, db_b: OdeemContext
) -> None:
    await seed(db, "a", "b", "c")
    async with db:
        async with Tag.find().sort(Tag.id.asc()).stream() as rows:
            assert (await anext(rows)).id == "a"
            async with db_b:
                with pytest.raises(ContextMismatchError):
                    await anext(rows)
            assert (await anext(rows)).id == "b"
        with pytest.raises(ExpiredContextError):
            await anext(rows)
        opened = Tag.find().stream()
        rows = await opened.__aenter__()
    with pytest.raises(ExpiredContextError):
        await anext(rows)
    await opened.__aexit__(None, None, None)
    async with Tag.find().stream(using=db) as rows:
        assert len([row async for row in rows]) == 3


async def test_abandoned_generator_needs_a_single_use_scope(db: OdeemContext) -> None:
    """An abandoned generator is closed from another task."""

    async def shared() -> AsyncIterator[int]:
        async with db:
            yield 1

    async def single() -> AsyncIterator[int]:
        async with db.scope():
            yield 1

    seen = []

    async def start(generator: AsyncIterator[int]) -> None:
        await anext(generator)
        seen.append(_active.get())

    first, second = shared(), single()
    await asyncio.create_task(start(first))
    await asyncio.create_task(start(second))
    with pytest.raises(ScopeExitError):
        await first.aclose()  # type: ignore[attr-defined]
    await second.aclose()  # type: ignore[attr-defined]
    assert [scope.active for scope in seen if scope] == [True, False]
    assert _active.get() is None


async def test_known_limit_suspended_generator_leaks_scope_to_its_caller(db: OdeemContext) -> None:
    """Python does not isolate `ContextVar` in generators: the caller sees it between `yield`s."""

    async def rows() -> AsyncIterator[int]:
        async with db:
            yield 1

    generator = rows()
    await anext(generator)
    leaked = _active.get()
    assert leaked is not None and leaked.context is db
    await generator.aclose()  # type: ignore[attr-defined]
    assert _active.get() is None and not leaked.active


async def test_activation_does_not_touch_the_server() -> None:
    client: AsyncMongoClient = AsyncMongoClient("mongodb://127.0.0.1:1", connect=False)
    async with OdeemContext(client["x"]):
        assert Note.find().compile().collection == "notes"
        assert NoteCreate(title="a", body="b")
    await client.close()


async def test_a_cursor_that_fails_to_close_does_not_leave_the_rest_open(db: OdeemContext) -> None:
    done: list[str] = []

    async def fails() -> None:
        raise RuntimeError("cannot close")

    async def closes() -> None:
        done.append("closed")

    async def running() -> None:
        scope = _active.get()
        assert scope is not None
        async with scope.track():
            started.set()
            await asyncio.sleep(0.02)
            done.append("finished")

    started = asyncio.Event()
    with pytest.raises(RuntimeError, match="cannot close") as caught:
        async with db.scope():
            scope = _active.get()
            assert scope is not None
            # They are kept in a set: with several of each, no order would hide the problem.
            for closer in (fails, closes) * 3:
                scope.on_close(lambda closer=closer: closer())
            task = asyncio.create_task(running())
            await started.wait()
    assert sorted(done) == ["closed", "closed", "closed", "finished"]
    assert caught.value.__notes__ == ["2 more cursors failed to close"]
    assert _active.get() is None
    await task
