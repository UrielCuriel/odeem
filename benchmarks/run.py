"""What Odeem costs on top of PyMongo, compared with hand-written Pydantic and Beanie.

    uv run --with beanie==2.4.0 python benchmarks/run.py --json results.json

To measure a published version instead of the working tree, which must have all that is measured:

    uv run --no-project --with odeem==X --with beanie==2.4.0 python benchmarks/run.py

`summarize.py` joins several runs into the file that others read.

Needs `ODEEM_MONGO_RS`, like the tests. `--offline` skips everything that talks to MongoDB, and
Beanie is skipped when it is not installed. Every run uses databases of its own and drops them.

Two times per operation: wall time, which includes the server, and CPU time of this process, which
does not and is the one to compare. Variants take turns in random order in every round, so that a
slow moment of the machine does not count against only one of them. Memory is measured apart,
because tracing it slows everything down.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import platform
import random
import statistics
import sys
import time
import tracemalloc
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any
from uuid import uuid4

import models as m
from bson import DBRef, ObjectId
from odeem import OdeemContext, load_refs
from odeem.codec import decode, encode
from odeem.state import remember
from pymongo import AsyncMongoClient, UpdateOne

try:
    import beanie
    import beanie_models as b
    from beanie.odm.operators.update.general import Set
except ImportError:
    beanie = None  # type: ignore[assignment]

type Operation = Callable[[int], Awaitable[Any]]

FORMAT = 1
"""Version of the JSON format. Increase it when a reader would have to change."""

SMALL, LARGE = 1000, 100
EVENTS, PAGE, PAGE_AFTER = 10_000, 20, 5_000
COMMENTS, AUTHORS, TOGETHER = 100, 50, 50

PYMONGO, PYDANTIC, ODEEM = "pymongo", "pymongo_pydantic", "odeem"
BEANIE, BEANIE_STATE = "beanie", "beanie_state"
LABELS = {
    PYMONGO: "PyMongo (dict)",
    PYDANTIC: "PyMongo + Pydantic",
    ODEEM: "Odeem",
    BEANIE: "Beanie",
    BEANIE_STATE: "Beanie with state",
}
IDS = [ObjectId(f"{i:024x}") for i in range(SMALL)]
NOW = datetime(2026, 1, 2, 3, 4, 5, 678000, tzinfo=UTC)


def small(i: int) -> dict[str, Any]:
    return {
        "title": f"note {i}",
        "body": "x" * 200,
        "views": i,
        "tags": ["a", "b", "c"],
        "author": {"name": f"author {i}", "email": f"a{i}@example.com"},
        "created_at": NOW,
    }


def large(i: int) -> dict[str, Any]:
    lines = [{"sku": f"sku-{n}", "quantity": n + 1, "price": n * 1.5} for n in range(50)]
    return {"customer": f"customer {i}", "lines": lines, "created_at": NOW}


def event(i: int) -> dict[str, Any]:
    # Three events share each moment, so that the order needs the identity to break ties.
    return {"_id": ObjectId(f"{i:024x}"), "at": i // 3, "name": f"event {i}"}


def comment(i: int) -> dict[str, Any]:
    # Notes that no write scenario changes.
    return {"_id": IDS[i], "text": f"comment {i}", "note": IDS[100 + i % AUTHORS]}


def upserted(i: int) -> list[tuple[ObjectId, dict[str, Any]]]:
    """Half of these documents exist, and the other half do not."""
    ids = IDS[SMALL // 2 :] + [ObjectId(f"{SMALL + n:024x}") for n in range(SMALL // 2)]
    return [(key, {**small(n), "title": f"synced {i}"}) for n, key in enumerate(ids)]


def raw_upsert(document: dict[str, Any]) -> UpdateOne:
    rest = {k: v for k, v in document.items() if k not in ("_id", "title")}
    change = {"$set": {"title": document["title"]}, "$setOnInsert": rest}
    return UpdateOne({"_id": document["_id"]}, change, upsert=True)


def with_titles(comments: Any, titles: dict[Any, str]) -> list[dict[str, Any]]:
    return [{"text": c.text, "title": titles[c.note]} for c in comments]


# --------------------------------------------------------------------------- operations


async def raw_page(db: Any) -> list[dict[str, Any]]:
    """Cursor pagination by hand. One more document tells whether there is a next page."""
    last = event(PAGE_AFTER - 1)
    after = {
        "$or": [
            {"at": {"$gt": last["at"]}},
            {"at": last["at"], "_id": {"$gt": last["_id"]}},
        ]
    }
    found = db.events.find(after, sort=[("at", 1), ("_id", 1)], limit=PAGE + 1)
    return (await found.to_list())[:PAGE]


GROUP = [
    {"$unwind": "$lines"},
    {
        "$group": {
            "_id": "$lines.sku",
            "quantity": {"$sum": "$lines.quantity"},
            "price": {"$avg": "$lines.price"},
        }
    },
    {"$project": {"_id": 0, "sku": "$_id", "quantity": 1, "price": 1}},
    {"$sort": {"sku": 1}},
]


async def raw_group(db: Any) -> list[dict[str, Any]]:
    async with await db.orders.aggregate(GROUP) as cursor:
        found: list[dict[str, Any]] = await cursor.to_list()
    return found


def pymongo_operations(db: Any) -> dict[str, Operation]:
    async def insert(i: int) -> Any:
        return await db.notes.insert_one(small(i))

    async def modify(i: int) -> None:
        note = await db.notes.find_one({"_id": IDS[i % SMALL]})
        note["title"] = f"saved {i}"
        await db.notes.update_one({"_id": note["_id"]}, {"$set": {"title": note["title"]}})

    async def insert_many(i: int) -> None:
        await db.notes.insert_many([small(i) for _ in range(SMALL)])

    async def modify_many(i: int) -> None:
        notes = await db.notes.find().to_list()
        for note in notes:
            note["title"] = f"saved {i}"
        await db.notes.bulk_write(
            [UpdateOne({"_id": n["_id"]}, {"$set": {"title": n["title"]}}) for n in notes],
            ordered=False,
        )

    async def upsert_many(i: int) -> None:
        writes = [raw_upsert({"_id": key, **data}) for key, data in upserted(i)]
        await db.notes.bulk_write(writes, ordered=False)

    async def references(i: int) -> Any:
        comments = await db.comments.find().to_list()
        wanted = list({c["note"] for c in comments})
        notes = {n["_id"]: n for n in await db.notes.find({"_id": {"$in": wanted}}).to_list()}
        return [{"text": c["text"], "title": notes[c["note"]]["title"]} for c in comments]

    return {
        "get": lambda i: db.notes.find_one({"_id": IDS[i % SMALL]}),
        "list_small": lambda i: db.notes.find().to_list(),
        "list_large": lambda i: db.orders.find().to_list(),
        "project": lambda i: db.notes.find({}, {"_id": 0, "title": 1, "views": 1}).to_list(),
        "insert": insert,
        "update": lambda i: db.notes.update_one(
            {"_id": IDS[i % SMALL]}, {"$set": {"title": f"changed {i}"}}
        ),
        "modify": modify,
        "insert_many": insert_many,
        "modify_many": modify_many,
        "upsert_many": upsert_many,
        "page": lambda i: raw_page(db),
        "references": references,
        "group": lambda i: raw_group(db),
    }


def pydantic_operations(db: Any) -> dict[str, Operation]:
    async def get(i: int) -> Any:
        return m.PlainNote.model_validate(await db.notes.find_one({"_id": IDS[i % SMALL]}))

    async def list_small(i: int) -> Any:
        return [m.PlainNote.model_validate(d) for d in await db.notes.find().to_list()]

    async def list_large(i: int) -> Any:
        return [m.PlainOrder.model_validate(d) for d in await db.orders.find().to_list()]

    async def project(i: int) -> Any:
        found = await db.notes.find({}, {"_id": 0, "title": 1, "views": 1}).to_list()
        return [m.PlainSummary.model_validate(d) for d in found]

    async def insert(i: int) -> Any:
        note = m.PlainNote.model_validate({"_id": ObjectId(), **small(i)})
        await db.notes.insert_one(note.model_dump(by_alias=True))

    async def modify(i: int) -> None:
        note = await get(i)
        note.title = f"saved {i}"
        await db.notes.update_one({"_id": note.id}, {"$set": {"title": note.title}})

    async def insert_many(i: int) -> None:
        notes = [m.PlainNote.model_validate({"_id": ObjectId(), **small(i)}) for _ in range(SMALL)]
        await db.notes.insert_many([n.model_dump(by_alias=True) for n in notes])

    async def modify_many(i: int) -> None:
        notes = await list_small(i)
        for note in notes:
            note.title = f"saved {i}"
        await db.notes.bulk_write(
            [UpdateOne({"_id": n.id}, {"$set": {"title": n.title}}) for n in notes], ordered=False
        )

    async def upsert_many(i: int) -> None:
        notes = [m.PlainNote.model_validate({"_id": key, **data}) for key, data in upserted(i)]
        writes = [raw_upsert(n.model_dump(by_alias=True)) for n in notes]
        await db.notes.bulk_write(writes, ordered=False)

    async def page(i: int) -> Any:
        return [m.PlainEvent.model_validate(d) for d in await raw_page(db)]

    async def references(i: int) -> Any:
        comments = [m.PlainComment.model_validate(d) for d in await db.comments.find().to_list()]
        wanted = list({c.note for c in comments})
        found = await db.notes.find({"_id": {"$in": wanted}}).to_list()
        notes = [m.PlainNote.model_validate(d) for d in found]
        return with_titles(comments, {n.id: n.title for n in notes})

    async def group(i: int) -> Any:
        return [m.PlainSkuTotals.model_validate(d) for d in await raw_group(db)]

    # A direct update has nothing to validate by hand: it would be the PyMongo one again.
    return {
        "get": get,
        "list_small": list_small,
        "list_large": list_large,
        "project": project,
        "insert": insert,
        "modify": modify,
        "insert_many": insert_many,
        "modify_many": modify_many,
        "upsert_many": upsert_many,
        "page": page,
        "references": references,
        "group": group,
    }


def odeem_operations(cursor: str | None) -> dict[str, Operation]:
    async def modify(i: int) -> None:
        note = await m.Note.find().where(m.Note.id.eq(IDS[i % SMALL])).one()
        note.title = f"saved {i}"
        if not await note.save():
            raise RuntimeError("save() found nothing to write, so there is nothing to measure")

    async def insert_many(i: int) -> None:
        await m.Note.insert_many(m.NoteCreate.model_validate(small(i)) for _ in range(SMALL))

    async def modify_many(i: int) -> None:
        notes = await m.Note.find().to_list()
        for note in notes:
            note.title = f"saved {i}"
        await m.Note.save_many(notes)

    async def upsert_many(i: int) -> None:
        await m.Note.upsert_many(
            m.Note.update()
            .where(m.Note.id.eq(key))
            .set(m.Note.title, data["title"])
            .or_insert(m.Note.model_validate({"id": key, **data}))
            for key, data in upserted(i)
        )

    # A published version may not have them yet.
    bulk: dict[str, Operation] = {
        "insert_many": insert_many,
        "modify_many": modify_many,
        "upsert_many": upsert_many,
    }
    methods = {"insert_many": "insert_many", "modify_many": "save_many"}
    bulk = {k: op for k, op in bulk.items() if hasattr(m.Note, methods.get(k, k))}

    async def page(i: int) -> Any:
        return (await m.Event.find().sort(m.Event.at.asc()).page(PAGE, cursor)).items

    async def references(i: int) -> Any:
        comments = await m.Comment.find().to_list()
        notes = await load_refs(c.note for c in comments)
        return with_titles(comments, {ref: n.title for ref, n in notes.items()})

    return bulk | {
        "get": lambda i: m.Note.find().where(m.Note.id.eq(IDS[i % SMALL])).one(),
        "list_small": lambda i: m.Note.find().to_list(),
        "list_large": lambda i: m.Order.find().to_list(),
        "project": lambda i: m.Note.find().select(m.NoteSummary).to_list(),
        "insert": lambda i: m.Note.insert(m.NoteCreate.model_validate(small(i))),
        "update": lambda i: (
            m.Note.update()
            .where(m.Note.id.eq(IDS[i % SMALL]))
            .set(m.Note.title, f"changed {i}")
            .one()
        ),
        "modify": modify,
        "page": page,
        "references": references,
        "group": lambda i: m.Order.find().group(m.SkuTotals).sort(m.SkuTotals.sku.asc()).to_list(),
    }


def beanie_operations(note: Any, order: Any, *, state: bool) -> dict[str, Operation]:
    async def modify(i: int) -> None:
        found = await note.find_one(note.id == IDS[i % SMALL])
        found.title = f"saved {i}"
        await found.save_changes()

    async def modify_many(i: int) -> None:
        async with beanie.BulkWriter() as writer:
            for found in await note.find_all().to_list():
                found.title = f"saved {i}"
                await found.save_changes(bulk_writer=writer)

    async def update(i: int) -> Any:
        return await note.find_one(note.id == IDS[i % SMALL]).update(
            Set({note.title: f"changed {i}"})
        )

    async def get(i: int) -> Any:
        return await note.find_one(note.id == IDS[i % SMALL])

    async def references(i: int) -> Any:
        comments = await b.Comment.find_all(fetch_links=True).to_list()
        return [{"text": c.text, "title": c.note.title} for c in comments]

    result: dict[str, Operation] = {
        "get": get,
        "list_small": lambda i: note.find_all().to_list(),
        "list_large": lambda i: order.find_all().to_list(),
    }
    if state:
        # Only with state can Beanie send just what changed, as Odeem does.
        return result | {"modify": modify, "modify_many": modify_many}
    return result | {
        "project": lambda i: note.find_all().project(m.PlainSummary).to_list(),
        "insert": lambda i: note(**small(i)).insert(),
        # Beanie has no upserts in bulk.
        "insert_many": lambda i: note.insert_many([note(**small(i)) for _ in range(SMALL)]),
        "update": update,
        # Beanie has no cursors: this is what it offers to reach the same page.
        "page": lambda i: (
            b.Event.find_all().sort("at", "_id").skip(PAGE_AFTER).limit(PAGE).to_list()
        ),
        "references": references,
        "group": lambda i: order.aggregate(GROUP, projection_model=m.PlainSkuTotals).to_list(),
    }


def together(get: Operation) -> Operation:
    async def operation(i: int) -> Any:
        return await asyncio.gather(*(get(i * TOGETHER + n) for n in range(TOGETHER)))

    return operation


# ---------------------------------------------------------------------------- measuring

SCENARIOS = {
    # name: (description, operations per sample, documents per operation)
    "get": ("Read one document by id", 50, 1),
    "list_small": (f"Read {SMALL} small documents", 1, SMALL),
    "list_large": (f"Read {LARGE} documents with 50 embedded models", 1, LARGE),
    "project": (f"Read 2 fields of {SMALL} documents", 1, SMALL),
    "insert": ("Validate and insert one document", 50, 1),
    "update": ("Change one field by id, without reading", 50, 1),
    "modify": ("Read one document, change a field and save", 30, 1),
    "page": (f"Read a page of {PAGE}, {PAGE_AFTER} documents after the first", 20, PAGE),
    "references": (f"Read {COMMENTS} documents and the {AUTHORS} they refer to", 3, COMMENTS),
    "group": (f"Total 50 groups from {LARGE} documents with 50 embedded models", 5, 50),
    "concurrent": (f"Read {TOGETHER} documents by id at the same time", 2, TOGETHER),
    # Last, because they change every document and Beanie without state only does the first.
    "insert_many": (f"Validate and insert {SMALL} documents together", 1, SMALL),
    "modify_many": (f"Read {SMALL} documents, change a field and save them together", 1, SMALL),
    "upsert_many": (f"Upsert {SMALL} documents by id, half of them new", 1, SMALL),
}


BULK = ("insert_many", "modify_many", "upsert_many")


async def seed(db: Any, *, links: bool) -> None:
    await db.events.insert_many([event(i) for i in range(EVENTS)])
    await db.events.create_index([("at", 1), ("_id", 1)])
    comments = [comment(i) for i in range(COMMENTS)]
    if links:  # Beanie stores a DBRef
        comments = [{**c, "note": DBRef("notes", c["note"])} for c in comments]
    await db.comments.insert_many(comments)
    await db.notes.delete_many({})
    await db.notes.insert_many([{"_id": IDS[i], **small(i)} for i in range(SMALL)])
    await db.orders.delete_many({})
    await db.orders.insert_many([{"_id": IDS[i], **large(i)} for i in range(LARGE)])


def as_data(value: Any) -> Any:
    """Reduce any variant's result to the same plain shape."""
    if isinstance(value, list):
        return [as_data(v) for v in value]
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    if not isinstance(value, dict):
        return value
    value = dict(value)
    if "_id" in value:
        value["id"] = value.pop("_id")
    value.pop("revision_id", None)  # Beanie's own field
    return value


def measured(variants: dict[str, dict[str, Operation]]) -> list[str]:
    return [scenario for scenario in SCENARIOS if scenario in variants[ODEEM]]


async def check(databases: dict[str, Any], variants: dict[str, dict[str, Operation]]) -> None:
    """Fail unless all variants return and store the same: otherwise times mean nothing."""
    for scenario in measured(variants):
        seen: dict[str, Any] = {}
        for name, operations in variants.items():
            if scenario not in operations:
                continue
            result = await operations[scenario](7)
            if scenario in BULK:
                notes = databases[name].notes
                rows = await notes.find().sort("_id", 1).to_list()
                if scenario == "insert_many":
                    rows = [{**row, "_id": None} for row in rows if row["_id"] not in IDS]
                result = {"count": len(rows), "rows": [as_data(row) for row in rows]}
                await notes.delete_many({"_id": {"$nin": IDS}})
            if scenario in ("insert", "update", "modify"):
                query = {"_id": {"$nin": IDS}} if scenario == "insert" else {"_id": IDS[7]}
                result = await databases[name].notes.find_one(query)
                if scenario == "insert":
                    del result["_id"]
                    await databases[name].notes.delete_many({"_id": {"$nin": IDS}})
            seen[name] = as_data(result)
        expected = seen[PYMONGO]
        if different := [name for name, value in seen.items() if value != expected]:
            raise SystemExit(f"{scenario}: {different} do not match PyMongo")


async def measure_server(
    uri: str, rounds: int, rng: random.Random
) -> tuple[list[Any], list[Any], str]:
    client: AsyncMongoClient = AsyncMongoClient(
        uri, tz_aware=True, uuidRepresentation="standard", serverSelectionTimeoutMS=3000
    )
    prefix = f"odeem_bench_{uuid4().hex[:8]}"
    names = [PYMONGO, PYDANTIC, ODEEM, *([BEANIE, BEANIE_STATE] if beanie else [])]
    databases = {name: client[f"{prefix}_{i}"] for i, name in enumerate(names)}
    try:
        server = (await client.server_info())["version"]
        variants = {
            PYMONGO: pymongo_operations(databases[PYMONGO]),
            PYDANTIC: pydantic_operations(databases[PYDANTIC]),
        }
        if beanie:
            for name, note, order in (
                (BEANIE, b.Note, b.Order),
                (BEANIE_STATE, b.StateNote, b.StateOrder),
            ):
                await beanie.init_beanie(database=databases[name], document_models=[note, order])
                if name == BEANIE:
                    models = [note, order, b.Event, b.Comment]
                    await beanie.init_beanie(database=databases[name], document_models=models)
                variants[name] = beanie_operations(note, order, state=name == BEANIE_STATE)
        for name, db in databases.items():
            await seed(db, links=name in (BEANIE, BEANIE_STATE))
        results = []
        async with OdeemContext(databases[ODEEM]):
            start = await m.Event.find().sort(m.Event.at.asc()).page(PAGE_AFTER)
            variants[ODEEM] = odeem_operations(start.next)
            variants = {name: variants[name] for name in names}
            for ops in variants.values():
                ops["concurrent"] = together(ops["get"])
            await check(databases, variants)
            for scenario in measured(variants):
                title, operations, documents = SCENARIOS[scenario]
                samples: dict[str, tuple[list[float], list[float]]] = {
                    name: ([], []) for name, ops in variants.items() if scenario in ops
                }
                for turn in range(rounds + 1):  # the first one only warms up
                    for name in rng.sample(list(samples), len(samples)):
                        operation = variants[name][scenario]
                        wall = []
                        gc.collect()
                        cpu = time.process_time_ns()
                        for i in range(operations):
                            start = time.perf_counter_ns()
                            # Never repeats a value, or a write would have nothing to change.
                            await operation(SMALL + turn * operations + i)
                            wall.append((time.perf_counter_ns() - start) / 1000)
                        cpu = time.process_time_ns() - cpu
                        if turn:
                            samples[name][0].extend(wall)
                            samples[name][1].append(cpu / operations / 1000)
                        if scenario == "insert" or scenario in BULK:
                            await databases[name].notes.delete_many({"_id": {"$nin": IDS}})
                results.append(
                    {
                        "scenario": scenario,
                        "title": title,
                        "documents": documents,
                        "variants": {
                            name: {"wall_us": spread(wall), "cpu_us": spread(cpu)}
                            for name, (wall, cpu) in samples.items()
                        },
                    }
                )
            memory = await measure_memory(variants)
        return results, memory, server
    finally:
        for db in databases.values():
            await client.drop_database(db.name)
        await client.close()


async def measure_memory(variants: dict[str, dict[str, Operation]]) -> list[Any]:
    """What the result of a read occupies while the application keeps it, and the peak."""
    results = []
    for scenario in ("list_small", "list_large"):
        title, _, documents = SCENARIOS[scenario]
        found = {}
        for name, operations in variants.items():
            tracemalloc.start()
            await operations[scenario](0)  # what is allocated only once
            gc.collect()
            before, _ = tracemalloc.get_traced_memory()
            tracemalloc.reset_peak()
            kept = await operations[scenario](0)
            gc.collect()
            after, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            found[name] = {
                "kept_bytes": round((after - before) / len(kept)),
                "peak_bytes": round((peak - before) / len(kept)),
            }
        results.append(
            {"scenario": scenario, "title": title, "documents": documents, "variants": found}
        )
    return results


def spread(values: list[float]) -> dict[str, float]:
    cuts = statistics.quantiles(values, n=20, method="inclusive")
    return {
        "p10": round(cuts[1], 2),
        "median": round(statistics.median(values), 2),
        "p90": round(cuts[17], 2),
        "p95": round(cuts[18], 2),
    }


def measure_offline(rounds: int, rng: random.Random) -> list[Any]:
    """Where Odeem's own time goes, one step at a time and without a connection."""
    note, order = {"_id": IDS[0], **small(0)}, {"_id": IDS[0], **large(0)}
    results = []
    steps: dict[str, Callable[[], Any]] = {
        "Compile a filter by id": lambda: m.Note.find().where(m.Note.id.eq(IDS[0])).compile(),
        "Compile an update of one field": lambda: (
            m.Note.update()
            .where(m.Note.id.eq(IDS[0]))
            .set(m.Note.title, "changed")
            .compile(now=NOW)
        ),
    }
    for label, model, plain, document in (
        ("small", m.Note, m.PlainNote, note),
        ("large", m.Order, m.PlainOrder, order),
    ):
        data = decode(model, document)
        entity, plain_entity = model.model_validate(data), plain.model_validate(document)
        steps |= {
            f"Read, {label}: rename and convert (decode)": lambda t=model, d=document: decode(t, d),
            f"Read, {label}: validate with Pydantic": lambda t=model, d=data: t.model_validate(d),
            f"Read, {label}: keep what was read (remember)": lambda e=entity, d=document: remember(
                e, d
            ),
            f"Read, {label}: plain Pydantic, for reference": lambda t=plain, d=document: (
                t.model_validate(d)
            ),
            f"Write, {label}: encode": lambda e=entity: encode(e),
            f"Write, {label}: Pydantic model_dump, for reference": lambda e=plain_entity: (
                e.model_dump(by_alias=True)
            ),
        }
    samples: dict[str, list[float]] = {name: [] for name in steps}
    for turn in range(rounds + 1):
        for name in rng.sample(list(steps), len(steps)):
            step = steps[name]
            start = time.process_time_ns()
            for _ in range(200):
                step()
            if turn:
                samples[name].append((time.process_time_ns() - start) / 200 / 1000)
    for name, values in samples.items():
        results.append({"step": name, "cpu_us": spread(values)})
    return results


# ----------------------------------------------------------------------------- reporting


def tables(report: dict[str, Any]) -> str:
    lines = []
    for item in report["server"]:
        reference = item["variants"].get(PYDANTIC, item["variants"][PYMONGO])["cpu_us"]["median"]
        base = "Pydantic" if PYDANTIC in item["variants"] else "PyMongo"
        lines += [
            f"### {item['title']}",
            "",
            f"| Variant | CPU (µs) | p10 to p90 | vs {base} | Wall p50 (µs) | Wall p95 (µs) |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for name, value in item["variants"].items():
            cpu, wall = value["cpu_us"], value["wall_us"]
            lines.append(
                f"| {LABELS[name]} | {cpu['median']:,.0f} | {cpu['p10']:,.0f} to {cpu['p90']:,.0f} "
                f"| {cpu['median'] / reference:.2f}x "
                f"| {wall['median']:,.0f} | {wall['p95']:,.0f} |"
            )
        lines.append("")
    for item in report["memory"]:
        lines += [f"### Memory: {item['title']}", "", "| Variant | Kept (bytes/doc) | Peak |"]
        lines.append("| --- | ---: | ---: |")
        for name, value in item["variants"].items():
            kept, peak = value["kept_bytes"], value["peak_bytes"]
            lines.append(f"| {LABELS[name]} | {kept:,} | {peak:,} |")
        lines.append("")
    lines += ["### Steps without a connection", "", "| Step | CPU (µs) | p10 to p90 |"]
    lines.append("| --- | ---: | ---: |")
    for item in report["offline"]:
        cpu = item["cpu_us"]
        lines.append(
            f"| {item['step']} | {cpu['median']:.1f} | {cpu['p10']:.1f} to {cpu['p90']:.1f} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rounds", type=int, default=30, help="samples per variant")
    parser.add_argument("--seed", type=int, default=0, help="order in which variants take turns")
    parser.add_argument("--offline", action="store_true", help="skip what needs MongoDB")
    parser.add_argument("--json", type=Path, help="also write the full report here")
    args = parser.parse_args()
    uri = os.environ.get("ODEEM_MONGO_RS")
    if not uri and not args.offline:
        raise SystemExit("Set ODEEM_MONGO_RS, or use --offline")
    if not beanie and not args.offline:
        print("Beanie is not installed: it will not be compared", file=sys.stderr)

    rng = random.Random(args.seed)
    server: list[Any] = []
    memory: list[Any] = []
    mongodb = None
    if uri and not args.offline:
        server, memory, mongodb = asyncio.run(measure_server(uri, args.rounds, rng))
    packages = ["odeem", "pydantic", "pymongo", *(["beanie"] if beanie else [])]
    report = {
        "format": FORMAT,
        "date": datetime.now(UTC).date().isoformat(),
        "labels": LABELS,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "cpus": os.cpu_count(),
            "mongodb": mongodb,
            "rounds": args.rounds,
            "seed": args.seed,
            **{name: version(name) for name in packages},
        },
        "server": server,
        "memory": memory,
        "offline": measure_offline(args.rounds, rng),
    }
    print(json.dumps(report["environment"]))
    print()
    print(tables(report))
    if args.json:
        args.json.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
