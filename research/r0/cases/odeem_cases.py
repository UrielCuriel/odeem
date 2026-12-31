"""R0 cases for the Odeem P0 prototype (packages/odeem, PR 1), with the same harness."""

import asyncio
from datetime import datetime, timezone
from typing import Annotated, Any

from odeem import (
    Attr, BsonName, OdeemContext, Contract, CreatedAt, Embedded, Generated, Id, Internal, Model,
    UpdatedAt, default, default_factory, metadata, transaction,
)
from pydantic import Field
from pymongo import AsyncMongoClient

from common import RECORDER, RS_URI, SOLO_URI, aattempt, case, run_cases, attempt, clean


class Meta(Embedded):
    source: Attr[str] = default("web")
    rating: Attr[int] = default(0)


class Note(Model, collection="notes"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[Annotated[str, Field(min_length=1, max_length=80)]]
    body: Attr[str] = default("")
    internal_tag: Attr[Annotated[str, Internal(), BsonName("itag")]] = default("default")
    status: Attr[str] = default("new")
    meta: Attr[Meta] = default_factory(Meta)
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


class NoteCreate(Contract[Note]):
    title: str
    body: str


CONTROL: Any = None
CLIENT: Any = None
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def prepare() -> Any:
    global CONTROL, CLIENT
    CONTROL = clean()
    if CLIENT is None:
        CLIENT = AsyncMongoClient(RS_URI, event_listeners=[RECORDER], tz_aware=True)
    RECORDER.drain()
    return CONTROL["r0_a"]


async def new_note(title: str, tag: str = "default") -> Note:
    return await Note.insert(NoteCreate(title=title, body="b"), internal_tag=tag)


@case("R01", "Complete model, valid/invalid, without MongoDB")
def r01() -> dict:
    v = {"id": Id(), "created_at": NOW, "updated_at": NOW}
    return {"valid": attempt(lambda: Note(title="Hello", **v)), "invalid": attempt(lambda: Note(title="", **v))}


@case("R02", "Public metadata without a connection")
def r02() -> dict:
    return {"descriptor": attempt(lambda: metadata(Note).fields["internal_tag"]) }


@case("R03", "Contracts in FastAPI")
def r03() -> dict:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.post("/notes")
    def create(n: NoteCreate) -> dict[str, str]:
        return {"title": n.title}

    c = TestClient(app)
    ok = {"title": "a", "body": "b"}

    def internal() -> Any:
        class Bad(Contract[Note]):
            internal_tag: str
        return Bad

    return {"valid": c.post("/notes", json=ok).status_code,
            "inherited_constraint": c.post("/notes", json={**ok, "title": ""}).status_code,
            "internal_field": c.post("/notes", json={**ok, "internal_tag": "x"}).status_code,
            "declaring_an_internal_field": attempt(internal)}


@case("R04", "Same model in two databases at once")
async def r04() -> dict:
    prepare()
    ctx = {b: OdeemContext(CLIENT[b]) for b in ("r0_a", "r0_b")}

    async def write_in(b: str) -> None:
        async with ctx[b]:
            await asyncio.sleep(0)
            await new_note(f"in {b}")

    await asyncio.gather(*(write_in(b) for b in ("r0_a", "r0_b") * 5))
    out = {"concurrent": {b: CONTROL[b].notes.distinct("title") for b in ctx},
           "without_a_block": await aattempt(Note.find().to_list())}
    async with ctx["r0_a"]:
        q = Note.find()
    async with ctx["r0_b"]:
        out["query_built_in_a_run_in_b"] = sorted({n.title for n in await q.to_list()})

    async def child() -> Any:
        await asyncio.sleep(0.05)
        return await new_note("late")

    async with ctx["r0_a"]:
        t = asyncio.create_task(child())
    out["child_task_after_the_block_closes"] = await aattempt(t)
    return out


@case("R06", "Inspecting a filter/update without running it")
def r06() -> dict:
    return {"filter": attempt(lambda: Note.find().where(Note.internal_tag.eq("x")).compile()),
            "value_of_wrong_type": attempt(lambda: Note.find().where(Note.status.eq(5)).compile())}  # type: ignore


@case("R07", "Two chained sets and a parent/child conflict")
async def r07() -> dict:
    db = prepare()
    async with OdeemContext(CLIENT["r0_a"]):
        n = await new_note("t0")
        await Note.update().where(Note.id.eq(n.id)).set(Note.title, "t1").set(Note.body, "b1").one()
        d = db.notes.find_one({"_id": n.id})
        return {"final": [d["title"], d["body"]], "updated_at_changes": d["updated_at"] != d["created_at"],
                "same_path": attempt(lambda: Note.update().where(Note.id.eq(n.id)).set(Note.title, "a")
                                      .set(Note.title, "b").compile(now=NOW))}


@case("R12", "Sort, count with an alias")
async def r12() -> dict:
    prepare()
    async with OdeemContext(CLIENT["r0_a"]):
        for i in range(6):
            await new_note(f"n{i}", "ab"[i % 2])
        q = Note.find().where(Note.internal_tag.eq("a"))
        ordered = await Note.find().sort(Note.internal_tag.desc(), Note.title.asc()).to_list()
        return {"sort_with_alias": [n.title for n in ordered],
                "count": await q.count(), "count_with_limit_2": await aattempt(q.limit(2).count())}


@case("R13", "find_one_and_update and concurrent claiming")
async def r13() -> dict:
    prepare()
    async with OdeemContext(CLIENT["r0_a"]):
        for i in range(10):
            await new_note(f"n{i}")
        u = Note.update().where(Note.status.eq("new")).set(Note.status, "taken")
        r = await asyncio.gather(*(u.one_and_return("after") for _ in range(25)))
    ok = [n.title for n in r if n]
    return {"won": len(ok), "distinct": len(set(ok))}


@case("R14", "Real transaction, rollback and a server without support")
async def r14() -> dict:
    db = prepare()
    db.create_collection("notes")
    try:
        async with OdeemContext(CLIENT["r0_a"]), transaction():
            await new_note("without passing a session")
            raise RuntimeError("force rollback")
    except RuntimeError:
        pass
    solo_control = clean(SOLO_URI)
    solo = AsyncMongoClient(SOLO_URI)

    async def unsupported() -> None:
        async with OdeemContext(solo["r0_a"]), transaction():
            await new_note("standalone")

    out = {"left_after_rollback": db.notes.distinct("title"), "standalone": await aattempt(unsupported()),
           "written_on_standalone": solo_control["r0_a"].notes.count_documents({})}
    await solo.close()
    return out


if __name__ == "__main__":
    run_cases("odeem_p0", ["odeem", "fastapi"])
