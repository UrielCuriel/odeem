"""Changes of primary while a schedule runs. No occurrence may be enqueued twice, and it must go on.

It needs a replica set of three, and stops its primaries:
uv run python research/tasks/schedules.py 'mongodb://127.0.0.1:27201,127.0.0.1:27202,127.0.0.1:27203/?replicaSet=rs0'
"""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

from bson import ObjectId
from odeem import OdeemContext
from odeem_tasks import Run, ScheduleRecord, Task, TaskRecord, Worker
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

INTERVAL = timedelta(milliseconds=200)
START = datetime(1970, 1, 1, tzinfo=UTC)


class Tick(Task, kind="tick"):
    pass


def often(after: datetime) -> datetime:
    return START + INTERVAL * ((after - START) // INTERVAL + 1)


async def step_down(client: AsyncMongoClient[Any], command: dict[str, Any]) -> None:
    try:
        await client.admin.command(command)
    except PyMongoError as error:
        print(f"{next(iter(command))}: {type(error).__name__}")


async def main(url: str) -> None:
    client: AsyncMongoClient[Any] = AsyncMongoClient(url, w="majority")
    await client.drop_database("schedules_failover")
    context = OdeemContext(client.schedules_failover)
    print("MongoDB", (await client.server_info())["version"])
    plan = await TaskRecord.inspect_indexes(using=context)
    await client.schedules_failover.odeem_tasks.create_indexes(
        [c.declared.to_pymongo() for c in plan.missing if c.declared]
    )
    seen: dict[datetime, set[ObjectId]] = {}
    workers = [Worker(context, lease=timedelta(seconds=3)) for _ in range(4)]
    for worker in workers:

        @worker.handles(Tick, attempts=50, backoff=lambda attempt: timedelta(0))
        async def tick(task: Tick, run: Run) -> None:
            assert run.scheduled is not None
            seen.setdefault(run.scheduled, set()).add(run.id)

        worker.schedule("tick", Tick(), often)
    running = [asyncio.create_task(worker.run()) for worker in workers]
    await asyncio.sleep(3)
    await step_down(client, {"replSetStepDown": 5, "force": True})
    await asyncio.sleep(8)
    await step_down(client, {"shutdown": 1, "force": True})
    await asyncio.sleep(15)
    changed = len(seen)
    await asyncio.sleep(5)
    for worker in workers:
        worker.stop()
    await asyncio.gather(*running)
    dates = sorted(seen)
    longest = max(b - a for a, b in zip(dates, dates[1:], strict=False))
    twice = sum(len(ids) > 1 for ids in seen.values())
    print(f"{len(dates)} dates, {twice} enqueued twice, {longest} the longest gap")
    record = await ScheduleRecord.find().one(using=context)
    print("Last:", record.last and record.last.outcome)
    assert not twice and len(dates) > changed
    await client.close()


asyncio.run(main(sys.argv[1]))
