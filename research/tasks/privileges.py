"""The privileges that the guide gives are enough, and without any of them something fails.

It needs a replica set with access control: uv run python research/tasks/privileges.py 'mongodb://root:root@127.0.0.1:27210/'
"""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

from odeem import Attr, OdeemContext
from odeem_tasks import Run, Task, TaskRecord, Worker, indexes
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure

ENQUEUE = ["find", "insert", "update", "listIndexes", "listCollections"]
WORK = ["find", "update", "remove", "listIndexes", "listCollections"]
# What a worker with schedules needs besides that.
SCHEDULE = [*WORK, "insert", "schedules: find", "schedules: insert", "schedules: update"]


class Note(Task, kind="note"):
    text: Attr[str]


async def enqueue(context: OdeemContext) -> None:
    await Note(text="a").enqueue(using=context)
    await Note(text="a").enqueue(key="k", using=context)


async def work(context: OdeemContext) -> None:
    worker = Worker(context, lease=timedelta(seconds=1))

    @worker.handles(Note, attempts=2, backoff=lambda attempt: timedelta(0))
    async def note(task: Note, run: Run) -> None:
        if run.attempt == 1:
            raise ValueError
        await asyncio.sleep(0.5)

    async with asyncio.timeout(3):
        await worker.run(until_idle=True)


async def schedule(context: OdeemContext) -> None:
    """A worker that stores its schedule, enqueues twice and runs what it enqueued."""
    worker = Worker(context, lease=timedelta(seconds=1))
    done = 0

    @worker.handles(Note)
    async def note(task: Note, run: Run) -> None:
        nonlocal done
        done += 1
        if done == 2:
            worker.stop()

    half = timedelta(milliseconds=500)
    start = datetime(1970, 1, 1, tzinfo=UTC)
    worker.schedule("s", Note(text="a"), lambda after: start + half * ((after - start) // half + 1))
    async with asyncio.timeout(5):
        await worker.run()


async def main(url: str) -> None:
    root: AsyncMongoClient[Any] = AsyncMongoClient(url)
    database = root.tasks_auth
    print("MongoDB", (await root.server_info())["version"])
    for name, function, actions in (
        ("enqueue", enqueue, ENQUEUE),
        ("work", work, WORK),
        ("schedule", schedule, SCHEDULE),
    ):
        for without in (None, *actions):
            await root.drop_database(database.name)
            indexes._verified.clear()  # Another process would check again.
            context = OdeemContext(database)
            plan = await TaskRecord.inspect_indexes(using=context)
            await database.odeem_tasks.create_indexes(
                [c.declared.to_pymongo() for c in plan.missing if c.declared]
            )
            if function is work:
                await enqueue(context)
            for command in ("dropAllUsersFromDatabase", "dropAllRolesFromDatabase"):
                await database.command(command)
            allowed = {a for a in actions if a != without}
            # `listCollections` is a privilege on the database, and the others on the collection.
            schedules = {a for a in allowed if a.startswith("schedules: ")}
            by_collection = {"odeem_tasks": allowed - {"listCollections"} - schedules}
            by_collection["odeem_schedules"] = {a.removeprefix("schedules: ") for a in schedules}
            by_collection[""] = allowed & {"listCollections"}
            privileges = [
                {"resource": {"db": database.name, "collection": c}, "actions": list(a)}
                for c, a in by_collection.items()
                if a
            ]
            await database.command("createRole", "limited", privileges=privileges, roles=[])
            await database.command("createUser", "app", pwd="app", roles=["limited"])
            address = url.split("@")[1].rstrip("/")
            client: AsyncMongoClient[Any] = AsyncMongoClient(
                f"mongodb://app:app@{address}/?authSource={database.name}", w="majority"
            )
            try:
                await function(OdeemContext(client[database.name]))
                result = "works"
            except OperationFailure as error:
                result = f"fails with code {error.code}"
            except TimeoutError:
                result = "does not end"
            left = await database.odeem_tasks.count_documents({})
            print(f"{name}, without {without}: {result}, {left} tasks left")
            await client.close()
    await root.close()


asyncio.run(main(sys.argv[1]))
