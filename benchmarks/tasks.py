"""Cost of odeem-tasks against doing the same with PyMongo, without its checks.

ODEEM_MONGO_RS=... uv run --all-packages benchmarks/tasks.py [tasks]
"""

import asyncio
import os
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from odeem import Attr, OdeemContext
from odeem_tasks import Run, Task, TaskRecord, Worker, every
from pymongo import AsyncMongoClient

COUNT = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
ROUNDS = 5


class Work(Task, kind="work"):
    user: Attr[str]
    number: Attr[int]


async def occurrences(db: OdeemContext, tasks: Any) -> None:
    """What a schedule costs each time it is looked at, and each time it enqueues."""
    worker = Worker(db)
    worker.schedule("s", Work(user="ada", number=1), every(timedelta(hours=1)))
    scheduler = worker._scheduler
    await scheduler.prepare()
    looks: list[float] = []
    decisions: list[float] = []
    for _ in range(200):
        start = time.perf_counter()
        await scheduler.look_once()
        looks.append(time.perf_counter() - start)
        await tasks.delete_many({})
        await db.database["odeem_schedules"].update_one(
            {}, [{"$set": {"next": {"$subtract": ["$$NOW", 5]}}}]
        )
        start = time.perf_counter()
        await scheduler.look_once()
        decisions.append(time.perf_counter() - start)
        assert await tasks.count_documents({}) == 1
    await tasks.delete_many({})
    print(f"Look at a schedule: {median(looks) * 1e3:.2f} ms")
    print(f"Look, move it and enqueue: {median(decisions) * 1e3:.2f} ms")


async def main() -> None:
    async with AsyncMongoClient(os.environ["ODEEM_MONGO_RS"], w="majority") as client:
        await client.drop_database("odeem_bench_tasks")
        database = client["odeem_bench_tasks"]
        db = OdeemContext(database)
        plan = await TaskRecord.inspect_indexes(using=db)
        tasks = database["odeem_tasks"]
        await tasks.create_indexes([c.declared.to_pymongo() for c in plan.missing if c.declared])

        def document(number: int, **more: Any) -> dict[str, Any]:
            now = datetime.now(UTC)
            data = {"user": "ada", "number": number}
            return {
                "kind": "work",
                "data": data,
                "created_at": now,
                "due": now,
                "attempt": 0,
            } | more

        async def fill() -> None:
            await tasks.delete_many({})
            await tasks.insert_many([document(n) for n in range(COUNT)])

        async def insert_plain() -> None:
            for n in range(COUNT):
                await tasks.insert_one(document(n))

        async def enqueue() -> None:
            async with db:
                for n in range(COUNT):
                    await Work(user="ada", number=n).enqueue()

        async def enqueue_with_key() -> None:
            async with db:
                for n in range(COUNT):
                    await Work(user="ada", number=n).enqueue(key=str(n))

        async def take_plain() -> None:
            async def loop() -> None:
                while True:
                    now = datetime.now(UTC)
                    found = await tasks.find_one_and_update(
                        {"kind": "work", "due": {"$lte": now}},
                        {"$set": {"due": now + timedelta(minutes=1)}, "$inc": {"attempt": 1}},
                        sort=[("due", 1)],
                    )
                    if found is None:
                        return
                    await tasks.delete_one({"_id": found["_id"]})

            await asyncio.gather(*(loop() for _ in range(10)))

        def work(finish: bool) -> Callable[[], Awaitable[None]]:
            async def run() -> None:
                worker = Worker(db, concurrency=10)

                @worker.handles(Work)
                async def handler(task: Work, run: Run) -> None:
                    if finish:
                        async with run.finish():
                            pass

                await worker.run(until_idle=True)

            return run

        async def nothing() -> None:
            await tasks.delete_many({})

        cases: dict[str, tuple[Callable[[], Awaitable[None]], Callable[[], Awaitable[None]]]] = {
            "insert_one with PyMongo": (nothing, insert_plain),
            "enqueue()": (nothing, enqueue),
            "enqueue(key=)": (nothing, enqueue_with_key),
            "10 loops with PyMongo": (fill, take_plain),
            "Worker, concurrency=10": (fill, work(False)),
            "The same with run.finish()": (fill, work(True)),
        }
        found: dict[str, list[tuple[float, float]]] = {name: [] for name in cases}
        for _ in range(ROUNDS):
            for name, (before, case) in cases.items():
                await before()
                start, cpu = time.perf_counter(), time.process_time()
                await case()
                found[name].append((time.perf_counter() - start, time.process_time() - cpu))
        print("MongoDB", (await client.server_info())["version"], f"{COUNT} tasks, {ROUNDS} rounds")
        for name, times in found.items():
            total, cpu = (median(t[i] for t in times) / COUNT * 1e3 for i in (0, 1))
            print(f"{name:30} {total:6.2f} ms {cpu:6.2f} ms of CPU {1000 / total:7.0f} per second")

        await nothing()
        await occurrences(db, tasks)
        for schedules in (0, 10):
            worker = Worker(db)
            worker.handles(Work)(None)  # type: ignore[arg-type]
            for n in range(schedules):
                worker.schedule(f"idle {n}", Work(user="ada", number=n), every(timedelta(days=9)))
            running = asyncio.create_task(worker.run())
            await asyncio.sleep(0.5)
            cpu = time.process_time()
            await asyncio.sleep(10)
            used = (time.process_time() - cpu) * 10
            print(f"Idle worker with {schedules} schedules: {used:.2f} % of a CPU")
            worker.stop()
            await running
        await client.drop_database("odeem_bench_tasks")


asyncio.run(main())
