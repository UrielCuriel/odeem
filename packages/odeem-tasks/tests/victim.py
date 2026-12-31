"""A worker in a process of its own, to kill it. Prints a line when it gets to the point."""

import asyncio
import os
import signal
import sys
from datetime import timedelta

from kinds import Note, Other, no_wait, often, worker
from odeem import OdeemContext
from odeem_tasks import Run
from pymongo import AsyncMongoClient


async def main(url: str, name: str, moment: str, attempts: int) -> None:
    client: AsyncMongoClient = AsyncMongoClient(url, w="majority")
    context = OdeemContext(client[name])
    calls = client[name]["calls"]
    victim = worker(context, grace=timedelta(milliseconds=300))

    @victim.handles(Note, attempts=attempts, backoff=no_wait)
    async def note(task: Note, run: Run) -> None:
        await calls.insert_one({"attempt": run.attempt})
        if moment == "during":
            os.kill(os.getpid(), signal.SIGKILL)
        if moment == "blocked":
            print("ready", flush=True)
            await asyncio.sleep(60)

    if moment == "schedule":
        done = client[name]["done"]

        @victim.handles(Other, attempts=attempts)
        async def other(task: Other, run: Run) -> None:
            await done.insert_one({"scheduled": run.scheduled})

        victim.schedule("s", Other(), often)
    if moment == "before":
        victim._start = lambda document: os.kill(os.getpid(), signal.SIGKILL)  # type: ignore
    if moment == "after":
        victim._finish = lambda run: os.kill(os.getpid(), signal.SIGKILL)  # type: ignore
    await victim.run()
    await client.close()
    print("stopped", flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])))
