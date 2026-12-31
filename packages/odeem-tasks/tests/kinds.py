"""Tasks for the tests, also used by the processes that they start."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from odeem import Attr, Model, OdeemContext, Ref, default
from odeem_tasks import Task, TaskRecord, Worker
from pymongo import AsyncMongoClient

SOON = timedelta(milliseconds=50)
SECOND = timedelta(seconds=1)


class Order(Model, collection="orders"):
    id: Attr[str]
    total: Attr[Decimal]
    receipts: Attr[int] = default(0)


class SendReceipt(Task, kind="send_receipt"):
    order: Attr[Ref[Order]]
    amount: Attr[Decimal]


class Note(Task, kind="note"):
    text: Attr[str]


class Other(Task, kind="other"):
    text: Attr[str] = default("")


def no_wait(attempt: int) -> timedelta:
    return timedelta(0)


def often(after: datetime) -> datetime:
    """A calendar of every half second: `every()` starts at ten."""
    half = timedelta(milliseconds=500)
    start = datetime(1970, 1, 1, tzinfo=UTC)
    return start + half * ((after - start) // half + 1)


def worker(context: OdeemContext, **options: Any) -> Worker:
    return Worker(context, **{"poll": SOON, "lease": SECOND, **options})


@asynccontextmanager
async def strict(db: OdeemContext, url: str | None = None, **options: Any) -> AsyncIterator[Any]:
    """The same database with another client."""
    if url is None:
        host, port = await db.database.client.address  # type: ignore[misc]
        url = f"mongodb://{host}:{port}/?directConnection=true"
    options = {"w": "majority", **options}
    if options["w"] is None:
        del options["w"]  # Whatever the server does by default.
    client: AsyncMongoClient[Any] = AsyncMongoClient(url, **options)
    try:
        yield OdeemContext(client[db.database.name])
    finally:
        await client.close()


async def create_indexes(context: OdeemContext) -> None:
    plan = await TaskRecord.inspect_indexes(using=context)
    await context.database[plan.collection].create_indexes(
        [c.declared.to_pymongo() for c in plan.missing if c.declared]
    )


async def records(context: OdeemContext) -> list[TaskRecord]:
    return await TaskRecord.find().sort(TaskRecord.id.asc()).to_list(using=context)


async def until(condition: Callable[[], Any], seconds: float = 8) -> None:
    async with asyncio.timeout(seconds):
        while True:
            result = condition()
            if asyncio.iscoroutine(result):
                result = await result
            if result:
                return
            await asyncio.sleep(0.02)
