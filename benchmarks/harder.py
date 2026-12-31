"""What Odeem costs where it has more to do than in `run.py`.

    python benchmarks/harder.py

Documents written before the model had all its fields, models whose validators rule out the fast
read, unions, writes that are rejected, a page that crosses into the null values, and a context
activated for every request. The reference does the same by hand with PyMongo and Pydantic, with
the same guarantees, and both must return the same.

It also counts the commands sent, which weigh more than CPU when the server is far. Only what the
two do is timed: these are not tests of what happens when the server fails.

Needs `ODEEM_MONGO_RS`, which may be any deployment. It uses databases of its own and drops them.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import os
import random
import time
import tracemalloc
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from bson import ObjectId
from odeem import Attr, Embedded, Id, Model, OdeemContext, Revision, default, default_factory
from odeem.errors import RevisionConflictError
from pydantic import BaseModel, Field, InstanceOf, field_validator
from pymongo import AsyncMongoClient
from pymongo.monitoring import CommandListener
from run import IDS, NOW, Operation, as_data, spread

DOCUMENTS, DRAWINGS, SHAPES, PAGE, TENANTS = 1000, 100, 50, 20, 4
TASKS, LAST = 10_000, 10
"""Half of the tasks have no date. The page starts after the one with this date."""


class Note(Model, collection="notes"):
    id: Attr[Id]
    title: Attr[str]
    body: Attr[str]
    created_at: Attr[datetime]
    revision: Attr[Annotated[int, Revision()]] = default(0)
    tags: Attr[list[str]] = default_factory(list[str])
    archived: Attr[bool] = default(False)


def not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("It cannot be blank")
    return value


class CheckedNote(Model, collection="notes"):
    id: Attr[Id]
    title: Attr[str]
    body: Attr[str]
    created_at: Attr[datetime]
    revision: Attr[Annotated[int, Revision()]] = default(0)
    tags: Attr[list[str]] = default_factory(list[str])
    archived: Attr[bool] = default(False)

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        return not_blank(value)


class Circle(Embedded):
    kind: Attr[Literal["circle"]]
    radius: Attr[float]


class Square(Embedded):
    kind: Attr[Literal["square"]]
    side: Attr[float]


class Drawing(Model, collection="drawings"):
    id: Attr[Id]
    shapes: Attr[list[Annotated[Circle | Square, Field(discriminator="kind")]]]


class Task(Model, collection="tasks"):
    id: Attr[Id]
    due: Attr[int | None]


class PlainNote(BaseModel):
    id: InstanceOf[ObjectId] = Field(alias="_id")
    title: str
    body: str
    created_at: datetime
    revision: int = 0
    tags: list[str] = Field(default_factory=list)
    archived: bool = False


class PlainCheckedNote(PlainNote):
    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        return not_blank(value)


class PlainCircle(BaseModel):
    kind: Literal["circle"]
    radius: float


class PlainSquare(BaseModel):
    kind: Literal["square"]
    side: float


class PlainDrawing(BaseModel):
    id: InstanceOf[ObjectId] = Field(alias="_id")
    shapes: list[Annotated[PlainCircle | PlainSquare, Field(discriminator="kind")]]


class PlainTask(BaseModel):
    id: InstanceOf[ObjectId] = Field(alias="_id")
    due: int | None


def note(i: int) -> dict[str, Any]:
    found = {"_id": IDS[i], "title": f"note {i}", "body": "x" * 200, "created_at": NOW}
    if i % 2:  # written by an older version, which had a field that is gone
        return found | {"legacy": i}
    return found | {"revision": 1, "tags": ["a", "b"], "archived": False}


def drawing(i: int) -> dict[str, Any]:
    kinds = ({"kind": "circle", "radius": 1.5}, {"kind": "square", "side": 2.5})
    return {"_id": IDS[i], "shapes": [kinds[n % 2] for n in range(SHAPES)]}


def task_id(i: int) -> ObjectId:
    return ObjectId(f"{i:024x}")


def task(i: int) -> dict[str, Any]:
    return {"_id": task_id(i), "due": i if i < TASKS / 2 else None}


SCENARIOS = {
    # name: (description, operations per sample)
    "old": (f"Read {DOCUMENTS} documents, half without the newest fields", 1),
    "validators": ("The same, for a model with a `@field_validator`", 1),
    "unions": (f"Read {DRAWINGS} documents with {SHAPES} embedded models of two types", 1),
    "conflict": ("Save an entity that someone else changed, which is rejected", 40),
    "null_page": (f"Read a page of {PAGE} that starts with values and ends with nulls", 20),
    "tenants": (f"Read one document from one of {TENANTS} databases, with its context", 40),
}
MEMORY = ("old", "validators", "unions")


class Commands(CommandListener):
    def __init__(self) -> None:
        self.count = 0

    def started(self, event: Any) -> None:
        self.count += 1

    def succeeded(self, event: Any) -> None: ...

    def failed(self, event: Any) -> None: ...


def by_hand(client: Any, names: list[str], stale: PlainNote) -> dict[str, Operation]:
    db = client[names[0]]

    async def conflict(i: int) -> str:
        changed = stale.model_copy(update={"title": f"changed {i}"})
        PlainNote.model_validate(changed.model_dump(by_alias=True))
        result = await db.notes.update_one(
            {"_id": changed.id, "revision": changed.revision},
            {"$set": {"title": changed.title}, "$inc": {"revision": 1}},
        )
        # Tell a conflict from a document that is gone.
        if not result.matched_count and await db.notes.find_one({"_id": changed.id}):
            return "conflict"
        raise RuntimeError("It should have been rejected")

    async def null_page(i: int) -> Any:
        # One query for each kind of value: in the same one, MongoDB would sort all of them.
        order = [("due", -1), ("_id", -1)]
        after = {"$or": [{"due": {"$lt": LAST}}, {"due": LAST, "_id": {"$lt": task_id(LAST)}}]}
        found = await db.tasks.find(after, sort=order, limit=PAGE + 1).to_list()
        missing = PAGE + 1 - len(found)
        found += await db.tasks.find({"due": None}, sort=order, limit=missing).to_list()
        return [PlainTask.model_validate(d) for d in found[:PAGE]]

    async def tenant(i: int) -> Any:
        found = await client[names[i % TENANTS]].notes.find_one({"_id": IDS[i % DOCUMENTS]})
        return PlainNote.model_validate(found)

    async def read(collection: str, model: type[BaseModel]) -> Any:
        return [model.model_validate(d) for d in await db[collection].find().to_list()]

    return {
        "old": lambda i: read("notes", PlainNote),
        "validators": lambda i: read("notes", PlainCheckedNote),
        "unions": lambda i: read("drawings", PlainDrawing),
        "conflict": conflict,
        "null_page": null_page,
        "tenants": tenant,
    }


def with_odeem(client: Any, names: list[str], stale: Note, cursor: str | None) -> dict[str, Any]:
    contexts = [OdeemContext(client[name]) for name in names]

    async def conflict(i: int) -> str:
        entity = stale.model_copy()
        entity.title = f"changed {i}"
        try:
            await entity.save()
        except RevisionConflictError:
            return "conflict"
        raise RuntimeError("It should have been rejected")

    async def null_page(i: int) -> Any:
        return (await Task.find().sort(Task.due.desc()).page(PAGE, cursor)).items

    async def tenant(i: int) -> Any:
        async with contexts[i % TENANTS]:
            return await Note.find().where(Note.id.eq(IDS[i % DOCUMENTS])).one()

    return {
        "old": lambda i: Note.find().to_list(),
        "validators": lambda i: CheckedNote.find().to_list(),
        "unions": lambda i: Drawing.find().to_list(),
        "conflict": conflict,
        "null_page": null_page,
        "tenants": tenant,
    }


async def seed(client: Any, names: list[str]) -> None:
    for name in names:
        await client[name].notes.insert_many([note(i) for i in range(DOCUMENTS)])
    db = client[names[0]]
    await db.drawings.insert_many([drawing(i) for i in range(DRAWINGS)])
    await db.tasks.insert_many([task(i) for i in range(TASKS)])
    await db.tasks.create_index([("due", -1), ("_id", -1)])


async def kept(operation: Operation) -> tuple[int, int]:
    """Bytes per document while the application keeps the result, and at the peak."""
    tracemalloc.start()
    await operation(0)  # what is allocated only once
    gc.collect()
    before, _ = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    found = await operation(0)
    gc.collect()
    after, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return round((after - before) / len(found)), round((peak - before) / len(found))


async def measure(uri: str, rounds: int, rng: random.Random) -> list[str]:
    commands = Commands()
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(
        uri,
        tz_aware=True,
        uuidRepresentation="standard",
        serverSelectionTimeoutMS=3000,
        event_listeners=[commands],
    )
    prefix = f"odeem_harder_{uuid4().hex[:8]}"
    names = [f"{prefix}_{i}" for i in range(TENANTS)]
    lines = [
        "| Operation | CPU by hand (µs) | CPU Odeem (µs) | Ratio | Wall p50 / p95 by hand (ms) "
        "| Wall p50 / p95 Odeem (ms) | Commands | Kept / peak by hand | Kept / peak Odeem |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    try:
        await seed(client, names)
        notes = client[names[0]].notes
        async with OdeemContext(client[names[0]]):
            stale = await Note.find().where(Note.id.eq(IDS[0])).one()
            plain = PlainNote.model_validate(await notes.find_one({"_id": IDS[0]}))
            await notes.update_one({"_id": IDS[0]}, {"$inc": {"revision": 1}})
            first = await Task.find().sort(Task.due.desc()).page(TASKS // 2 - LAST)
            variants = {
                "hand": by_hand(client, names, plain),
                "odeem": with_odeem(client, names, stale, first.next),
            }
            for scenario, (title, operations) in SCENARIOS.items():
                sent, results = [], []
                for ops in variants.values():
                    commands.count = 0
                    results.append(as_data(await ops[scenario](7)))
                    sent.append(commands.count)
                if results[0] != results[1]:
                    raise SystemExit(f"{scenario}: the results are not the same")
                cpus: dict[str, list[float]] = {name: [] for name in variants}
                walls: dict[str, list[float]] = {name: [] for name in variants}
                for turn in range(rounds + 1):  # the first one only warms up
                    for name in rng.sample(list(variants), len(variants)):
                        operation = variants[name][scenario]
                        gc.collect()
                        cpu, wall = time.process_time_ns(), []
                        for i in range(operations):
                            start = time.perf_counter_ns()
                            await operation(turn * operations + i)
                            wall.append((time.perf_counter_ns() - start) / 1e6)
                        if turn:
                            cpus[name].append((time.process_time_ns() - cpu) / operations / 1000)
                            walls[name] += wall
                hand, odeem = (spread(cpus[name])["p10"] for name in variants)
                times = [spread(walls[name]) for name in variants]
                memory = ["—", "—"]
                if scenario in MEMORY:
                    found = [await kept(ops[scenario]) for ops in variants.values()]
                    memory = [f"{a:,} / {b:,}" for a, b in found]
                lines.append(
                    f"| {title} | {hand:,.0f} | {odeem:,.0f} | {odeem / hand:.2f}x | "
                    + " | ".join(f"{t['median']:.2f} / {t['p95']:.2f}" for t in times)
                    + f" | {sent[0]} and {sent[1]} | "
                    + " | ".join(memory)
                    + " |"
                )
        return lines
    finally:
        for name in names:
            await client.drop_database(name)
        await client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rounds", type=int, default=25, help="samples per variant")
    parser.add_argument("--seed", type=int, default=0, help="order in which variants take turns")
    args = parser.parse_args()
    uri = os.environ.get("ODEEM_MONGO_RS")
    if not uri:
        raise SystemExit("Set ODEEM_MONGO_RS")
    print("\n".join(asyncio.run(measure(uri, args.rounds, random.Random(args.seed)))))


if __name__ == "__main__":
    main()
