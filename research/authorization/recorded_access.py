"""Can what a program needs be learnt by watching it run, without touching Odeem?

A PyMongo listener notes which command each operation sends and to which collection. The result is
compared with the answer of `minimal_privileges.py`, found by trying roles.

    ODEEM_AUTH_ADMIN='mongodb://root:root@127.0.0.1:27217/?directConnection=true' \
        uv run python research/authorization/recorded_access.py
"""

import asyncio
import os
from typing import Any

import minimal_privileges as trial
from odeem import OdeemContext
from pymongo import AsyncMongoClient
from pymongo.monitoring import (
    CommandFailedEvent,
    CommandListener,
    CommandStartedEvent,
    CommandSucceededEvent,
)

ACTIONS = {
    "find": {"find"},
    "aggregate": {"find"},  # $out, $merge and $lookup would need a look at the pipeline
    "count": {"find"},
    "distinct": {"find"},
    "insert": {"insert"},
    "update": {"update"},
    "delete": {"remove"},
    "findAndModify": {"find", "update"},
    "listIndexes": {"listIndexes"},
    "listCollections": {"listCollections"},
}
FREE = {
    "hello",
    "ping",
    "getMore",
    "killCursors",
    "endSessions",
    "commitTransaction",
    "saslContinue",
}


class Recorder(CommandListener):
    def __init__(self) -> None:
        self.seen: set[str] = set()
        self.unknown: set[str] = set()

    def started(self, event: CommandStartedEvent) -> None:
        name, command = event.command_name, event.command
        if name == "explain":
            name = next(iter(command["explain"]))
        if name == "bulkWrite":
            self.seen |= {a for op in command["ops"] for a in ACTIONS[next(iter(op))]}
        elif name in ACTIONS:
            self.seen |= ACTIONS[name]
        elif name not in FREE:
            self.unknown.add(name)

    def succeeded(self, event: CommandSucceededEvent) -> None: ...
    def failed(self, event: CommandFailedEvent) -> None: ...


async def main() -> None:
    recorder = Recorder()
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        os.environ["ODEEM_AUTH_ADMIN"], event_listeners=[recorder]
    )
    context = OdeemContext(client[trial.DATABASE])
    for label, run in trial.OPERATIONS.items():
        await trial.reset()
        entity = await trial.stored()
        recorder.seen.clear()
        await run(context, entity)
        print(f"{label:32}", "+".join(sorted(recorder.seen)), *recorder.unknown)
    await client.close()
    await trial.admin.close()


if __name__ == "__main__":
    asyncio.run(main())
