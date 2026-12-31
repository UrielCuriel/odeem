"""Changes of primary while workers run. Every effect must be there once, and no task lost.

It needs a replica set of three, and stops its primaries:
uv run python research/tasks/failover.py 'mongodb://127.0.0.1:27201,127.0.0.1:27202,127.0.0.1:27203/?replicaSet=rs0'
"""

import asyncio
import sys
from collections import Counter
from datetime import timedelta
from typing import Any

from bson import ObjectId
from odeem import Attr, OdeemContext
from odeem.context import current_scope
from odeem_tasks import Run, Task, TaskRecord, Worker, task_counts
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

TASKS = 600


class Effect(Task, kind="effect"):
    number: Attr[int]


async def enqueue(context: OdeemContext, number: int) -> None:
    id = ObjectId()
    while True:
        try:
            await Effect(number=number).enqueue(id=id, using=context)
            return
        except PyMongoError:
            await asyncio.sleep(0.2)


async def step_down(client: AsyncMongoClient[Any], command: dict[str, Any]) -> None:
    try:
        await client.admin.command(command)
    except PyMongoError as error:
        print(f"{next(iter(command))}: {type(error).__name__}")


async def main(url: str) -> None:
    client: AsyncMongoClient[Any] = AsyncMongoClient(url, w="majority")
    await client.drop_database("tasks_failover")
    context = OdeemContext(client.tasks_failover)
    print("MongoDB", (await client.server_info())["version"])
    plan = await TaskRecord.inspect_indexes(using=context)
    await client.tasks_failover.odeem_tasks.create_indexes(
        [c.declared.to_pymongo() for c in plan.missing if c.declared]
    )
    await client.tasks_failover.create_collection("effects")
    errors: Counter[str] = Counter()
    runs = 0

    async def on_error(error: Exception, run: Run) -> None:
        errors[type(error).__name__] += 1

    workers = [
        Worker(context, concurrency=5, lease=timedelta(seconds=3), on_error=on_error)
        for _ in range(2)
    ]
    for worker in workers:

        @worker.handles(Effect, attempts=50, backoff=lambda attempt: timedelta(0))
        async def effect(task: Effect, run: Run) -> None:
            nonlocal runs
            runs += 1
            await asyncio.sleep(0.05)
            async with run.finish():
                scope = current_scope()
                # Without a unique index: a repeated effect would show.
                await scope.collection("effects").insert_one(
                    {"number": task.number}, session=scope.session
                )
                await asyncio.sleep(0.1)  # So that the changes find open transactions.

    running = [asyncio.create_task(worker.run()) for worker in workers]

    async def changes() -> None:
        await asyncio.sleep(1)
        await step_down(client, {"replSetStepDown": 5, "force": True})
        await asyncio.sleep(3)
        await step_down(client, {"shutdown": 1, "force": True})

    changing = asyncio.create_task(changes())
    for start in range(0, TASKS, 20):
        await asyncio.gather(*(enqueue(context, n) for n in range(start, start + 20)))
        await asyncio.sleep(0.2)
    await changing
    async with asyncio.timeout(60):
        while await task_counts(using=context):  # noqa: ASYNC110
            await asyncio.sleep(0.5)
    for worker in workers:
        worker.stop()
    await asyncio.gather(*running)
    numbers = [d["number"] async for d in client.tasks_failover.effects.find()]
    print(f"{TASKS} tasks, {runs} runs, {len(numbers)} effects; errors: {dict(errors)}")
    assert sorted(numbers) == list(range(TASKS))
    await client.close()


asyncio.run(main(sys.argv[1]))
