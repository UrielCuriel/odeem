"""R0 cases for ODMantic."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pymongo
from motor.motor_asyncio import AsyncIOMotorClient
from odmantic import AIOEngine, EmbeddedModel, Field, Model, ObjectId, Reference
from pymongo import IndexModel

from common import (
    RECORDER, RS_URI, SOLO_URI, aattempt, capture_logs, case, run_cases, attempt, clean,
)


def now() -> datetime:
    return datetime.now(timezone.utc)


class Meta(EmbeddedModel):
    source: str = "web"
    rating: int = 0


class Tag(Model):
    label: str
    model_config = {"collection": "tags"}


class Note(Model):
    title: str = Field(min_length=1, max_length=80)
    body: str = ""
    internal_tag: str = Field(default="default", key_name="itag")
    status: str = "new"
    meta: Meta = Meta()
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)
    model_config = {"collection": "notes"}


class Plain(Model):
    title: str
    body: str = ""
    model_config = {"collection": "plain"}


class Linked(Model):
    title: str
    tag: Tag = Reference()
    model_config = {"collection": "linked"}


class Partial(Model):
    kind: str
    code: str
    model_config = {
        "collection": "partial",
        "indexes": lambda: [
            IndexModel([("code", 1)], name="code_a", unique=True,
                       partialFilterExpression={"kind": "a"}),
            IndexModel([("code", 1)], name="code_b", unique=True,
                       partialFilterExpression={"kind": "b"}),
        ],
    }


class Mail(Model):
    email: str = Field(unique=True)
    model_config = {"collection": "mail"}


CONTROL: Any = None
CLIENT: Any = None


def prepare(base: str = "r0_a") -> tuple[Any, AIOEngine]:
    global CONTROL, CLIENT
    CONTROL = clean()
    if CLIENT is None:
        CLIENT = AsyncIOMotorClient(RS_URI, event_listeners=[RECORDER], tz_aware=True)
    RECORDER.drain()
    return CONTROL[base], AIOEngine(client=CLIENT, database=base)


@case("R01", "Complete model, valid/invalid, without MongoDB")
def r01() -> dict:
    return {
        "valid": attempt(lambda: Note(title="Hello")),
        "invalid": attempt(lambda: Note(title="")),
        "reference_by_id": attempt(lambda: Linked(title="x", tag=ObjectId())),
        "native_Optional_X_|_None": attempt(
            lambda: type("Opt", (Model,), {"__annotations__": {"a": "int | None"},
                                           "__module__": __name__, "a": None})()),
    }


@case("R02", "Public metadata without a connection")
def r02() -> dict:
    return {
        "pydantic_fields": {k: (str(f.annotation), f.alias) for k, f in Note.model_fields.items()},
        "collection_with_+Model": attempt(lambda: +Note),
        "bson_key_with_+Field": attempt(lambda: +Note.internal_tag),
        "__odm_fields__ (undocumented)": attempt(lambda: sorted(Note.__odm_fields__)),
        "declared_indexes": attempt(lambda: Note.model_config.get("indexes")),
    }


@case("R06", "Inspecting a filter/update without running it")
def r06() -> dict:
    return {
        "filter": attempt(lambda: dict((Note.internal_tag == "x") & (Note.meta.rating > 3))),
        "value_of_wrong_type": attempt(lambda: dict(Note.meta.rating > "not an int")),
        "missing_field": attempt(lambda: Note.titel == "a"),
        "missing_nested_field": attempt(lambda: Note.meta.ratign == 1),
        "update_builder": "there is no API to update by query",
    }


@case("R03", "Contracts: model as input and output in FastAPI")
def r03() -> dict:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.post("/notes", response_model=Note)
    def create(n: Note) -> Any:
        return n

    c = TestClient(app)
    r = c.post("/notes", json={"title": "a", "internal_tag": "injected", "id": "5f" * 12,
                               "created_at": "2000-01-01T00:00:00Z", "extra": 1})
    schemas = c.get("/openapi.json").json()["components"]["schemas"]
    return {
        "status_with_id_internal_and_extra": r.status_code, "response": r.json(),
        "fields_in_openapi": {k: sorted(v.get("properties", {})) for k, v in schemas.items()
                              if "Error" not in k},
        "Field(exclude=True)": attempt(lambda: Field(exclude=True)),
        "patch": "documented model_update(patch_model), with a hand-written BaseModel",
    }


@case("R04", "Same model in two databases at once")
async def r04() -> dict:
    prepare()
    engines = {b: AIOEngine(client=CLIENT, database=b) for b in ("r0_a", "r0_b")}
    await asyncio.gather(*(engines[b].save(Plain(title=f"in {b}")) for b in ("r0_a", "r0_b") * 5))
    return {"concurrent": {b: CONTROL[b].plain.distinct("title") for b in engines}}


@case("R07", "Two chained sets and a parent/child conflict")
async def r07() -> dict:
    db, m = prepare()
    n = await m.save(Plain(title="t0", body="b0"))
    RECORDER.drain()
    n.title, n.body = "t1", "b1"
    await m.save(n)
    return {"save_after_two_assignments": RECORDER.drain()[0]["updates"][0]["u"],
            "update_by_query": "not available; get_collection() is used with PyMongo/Motor"}


@case("R08", "Disjoint changes from two readers, and unknown fields")
async def r08() -> dict:
    db, m = prepare()
    out: dict[str, Any] = {}
    n = await m.save(Plain(title="t", body="b"))
    db.plain.update_one({"_id": n.id}, {"$set": {"other_service": 1}})
    a = await m.find_one(Plain, Plain.id == n.id)
    b = await m.find_one(Plain, Plain.id == n.id)
    a.title, b.body = "from A", "from B"
    RECORDER.drain()
    await m.save(a)
    out["save_command"] = RECORDER.drain()[0]
    await m.save(b)
    out["default_save"] = db.plain.find_one({"_id": n.id})
    k = await m.save(Note(title="t"))
    a = await m.find_one(Note, Note.id == k.id)
    b = await m.find_one(Note, Note.id == k.id)
    a.meta.source, b.meta.rating = "A", 9
    await m.save(a)
    await m.save(b)
    out["disjoint_submodel"] = db.notes.find_one({"_id": k.id})["meta"]
    db.plain.delete_one({"_id": n.id})
    a = Plain(id=n.id, title="deleted")
    out["optimistic_revision"] = "not available"
    z = await m.save(Plain(title="deleted", body="text_body"))
    z = await m.find_one(Plain, Plain.id == z.id)
    db.plain.delete_one({"_id": z.id})
    z.title = "change"
    await m.save(z)
    out["save_of_a_deleted_document"] = db.plain.find_one({"_id": z.id})
    return out


@case("R09", "Partial indexes with the same keys")
async def r09() -> dict:
    logged = capture_logs()
    db, m = prepare()
    out: dict[str, Any] = {
        "configure_database": await aattempt(m.configure_database([Partial])),
        "on_the_server": sorted(db.partial.index_information()),
    }
    db.mail.create_index("email", name="email_1")
    out["same_name_other_options"] = await aattempt(m.configure_database([Mail]))
    out["with_update_existing_indexes"] = await aattempt(
        m.configure_database([Mail], update_existing_indexes=True))
    out["log_warnings"] = logged
    return out


@case("R10", "Managed dates and encoding")
async def r10() -> dict:
    db, m = prepare()
    n = await m.save(Note(title="a"))
    previous = db.notes.find_one({"_id": n.id})["updated_at"]
    n.body = "x"
    await asyncio.sleep(0.005)
    await m.save(n)
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    naive = datetime(2026, 1, 1, 12, 0, 0, 123456)
    return {
        "save()": "does NOT update updated_at" if db.notes.find_one({"_id": n.id})["updated_at"] == previous
        else "updates updated_at",
        "naive_with_microseconds": attempt(lambda: Note(title="f", created_at=naive).created_at),
        "time_-06:00": attempt(lambda: Note(title="f", created_at=local).created_at),
        "submodel_in_raw_collection": await aattempt(
            m.get_collection(Note).update_one({"_id": n.id}, {"$set": {"meta": Meta()}})),
    }


@case("R11", "Reference by id without implicit loading")
async def r11() -> dict:
    db, m = prepare()
    t = await m.save(Tag(label="x"))
    RECORDER.drain()
    ids = [(await m.save(Linked(title=str(i), tag=t))).id for i in range(3)]
    out: dict[str, Any] = {
        "commands_when_saving_3": [next(iter(c)) for c in RECORDER.drain()],
        "bson": db.linked.find_one({"_id": ids[0]}),
    }
    docs = await m.find(Linked)
    out["commands_when_reading_3"] = [
        (next(iter(c)), [next(iter(e)) for e in c.get("pipeline", [])]) for c in RECORDER.drain()]
    out["type_read"] = type(docs[0].tag).__name__
    out["reading_only_the_id"] = "not available: Reference() always adds $lookup"
    db.tags.delete_many({})
    out["orphan_reference"] = await aattempt(m.find(Linked))
    return out


@case("R12", "Filter, sort, projection and count with an alias")
async def r12() -> dict:
    _, m = prepare()
    await m.save_all([Note(title=f"n{i}", internal_tag="ab"[i % 2]) for i in range(6)])
    RECORDER.drain()
    docs = await m.find(Note, Note.internal_tag == "a", sort=Note.title.desc(), limit=2)
    n = await m.count(Note, Note.internal_tag == "a")
    ordered = await m.find(Note, sort=(Note.internal_tag.desc(), Note.title))
    return {"titles": [d.title for d in docs], "count": n, "projection": "not available in find()",
            "sort_with_alias": [d.title for d in ordered], "commands": RECORDER.drain()}


@case("R13", "find_one_and_update and concurrent claiming")
async def r13() -> dict:
    _, m = prepare()
    await m.save_all([Note(title=f"n{i}") for i in range(10)])
    col = m.get_collection(Note)

    async def claim() -> Any:
        return await col.find_one_and_update(
            {+Note.status: "new"}, {"$set": {+Note.status: "taken"}},
            return_document=pymongo.ReturnDocument.AFTER)

    r = await asyncio.gather(*(claim() for _ in range(25)))
    ok = [Note.model_validate_doc(d).title for d in r if d]
    return {"via": "get_collection() + model_validate_doc()", "won": len(ok),
            "distinct": len(set(ok))}


@case("R14", "Real transaction, rollback and a server without support")
async def r14() -> dict:
    db, m = prepare()
    db.create_collection("plain")
    try:
        async with m.transaction() as t:
            await t.save(Plain(title="with session"))
            await m.save(Plain(title="used engine, not the transaction"))
            raise RuntimeError("force rollback")
    except RuntimeError:
        pass
    out = {"left_after_rollback": db.plain.distinct("title")}
    clean(SOLO_URI)
    solo = AIOEngine(client=AsyncIOMotorClient(SOLO_URI), database="r0_a")

    async def unsupported() -> None:
        async with solo.transaction() as t:
            await t.save(Plain(title="standalone"))
            await t.commit()

    out["standalone"] = await aattempt(unsupported())
    return out


if __name__ == "__main__":
    run_cases("odmantic", ["odmantic", "motor", "fastapi"])
