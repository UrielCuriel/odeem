"""R0 cases for Mongoz (it was not in RESEARCH.md; added because it is active)."""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import mongoz
from mongoz import Document, EmbeddedDocument, Index, Q, Registry
from pymongo import monitoring

from common import (
    RECORDER, RS_URI, aattempt, capture_logs, case, run_cases, attempt, clean,
)

# Registry only accepts the URI: the recorder is registered globally in PyMongo.
monitoring.register(RECORDER)
REGISTRY = Registry(RS_URI + "&tz_aware=true")


class Meta_(EmbeddedDocument):
    source: str = mongoz.String(default="web")
    rating: int = mongoz.Integer(default=0)


class Note(Document):
    title: str = mongoz.String(min_length=1, max_length=80)
    body: str = mongoz.String(default="")
    internal_tag: str = mongoz.String(default="default", alias="itag")
    status: str = mongoz.String(default="new")
    info: Meta_ = mongoz.Embed(Meta_, default=Meta_())
    created_at: datetime = mongoz.DateTime(auto_now_add=True)
    updated_at: datetime = mongoz.DateTime(auto_now=True)

    class Meta:
        registry = REGISTRY
        database = "r0_a"
        collection = "notes"


class Plain(Document):
    title: str = mongoz.String()
    body: str = mongoz.String(default="")

    class Meta:
        registry = REGISTRY
        database = "r0_a"
        collection = "plain"


class Partial(Document):
    kind: str = mongoz.String()
    code: str = mongoz.String()

    class Meta:
        registry = REGISTRY
        database = "r0_a"
        collection = "partial"
        indexes = [
            Index("code", name="code_a", unique=True, partialFilterExpression={"kind": "a"}),
            Index("code", name="code_b", unique=True, partialFilterExpression={"kind": "b"}),
        ]


CONTROL: Any = None


def prepare() -> Any:
    global CONTROL
    CONTROL = clean()
    RECORDER.drain()
    return CONTROL["r0_a"]


@case("R01", "Complete model, valid/invalid, without MongoDB")
def r01() -> dict:
    return {"valid": attempt(lambda: Plain(title="Hello")), "valid_with_dates": attempt(lambda: Note(title="a")),
            "invalid": attempt(lambda: Note(title=""))}


@case("R02", "Public metadata without a connection")
def r02() -> dict:
    return {"fields": {k: (str(f.annotation), f.alias) for k, f in Note.model_fields.items()},
            "collection": attempt(lambda: Note.meta.collection.name),
            "indexes": attempt(lambda: [i.name for i in Partial.meta.indexes])}


@case("R04", "Same model in two databases at once")
async def r04() -> dict:
    prepare()
    await asyncio.gather(*(Plain.objects.using(b).create(title=f"in {b}") for b in ("r0_a", "r0_b") * 5))
    return {"using()": {b: CONTROL[b].plain.distinct("title") for b in ("r0_a", "r0_b")},
            "ambient_context": "no: using() must be passed on in each query"}


@case("R06", "Inspecting a filter/update without running it")
def r06() -> dict:
    return {"internal_filter": attempt(lambda: Note.objects.filter(internal_tag="x")._pipeline()),
            "Q": attempt(lambda: Q.eq(Note.title, "a")),
            "value_of_wrong_type": attempt(lambda: Note.objects.filter(info__rating__gt="not int")._pipeline()),
            "missing_field": attempt(lambda: Note.objects.filter(titel="a")._pipeline())}


@case("R07", "Two fields in one update")
async def r07() -> dict:
    db = prepare()
    n = await Plain(title="t0", body="b0").create()
    RECORDER.drain()
    await n.update(title="t1", body="b1")
    out = {"update": RECORDER.drain()[0]["updates"][0]["u"], "final": db.plain.find_one({"_id": n.id})}
    out["missing_field"] = await aattempt(n.update(titel="x"))
    out["wrong_type"] = await aattempt(n.update(title=5))
    m = await Note(title="a").create()
    RECORDER.drain()
    out["alias"] = await aattempt(m.update(internal_tag="z"))
    out["update_with_alias"] = [c["updates"][0]["u"] for c in RECORDER.drain()]
    return out


@case("R08", "Disjoint changes from two readers, and unknown fields")
async def r08() -> dict:
    db = prepare()
    n = await Plain(title="t", body="b").create()
    db.plain.update_one({"_id": n.id}, {"$set": {"other_service": 1}})
    a, b = await Plain.objects.get(id=n.id), await Plain.objects.get(id=n.id)
    a.title, b.body = "from A", "from B"
    await a.save()
    await b.save()
    out: dict[str, Any] = {"default_save": db.plain.find_one({"_id": n.id})}
    a, b = await Plain.objects.get(id=n.id), await Plain.objects.get(id=n.id)
    await a.update(title="A2")
    await b.update(body="B2")
    out["update_by_fields"] = db.plain.find_one({"_id": n.id})
    db.plain.delete_one({"_id": n.id})
    out["save_of_a_deleted_document"] = await aattempt(a.save())
    return out


@case("R09", "Partial indexes with the same keys")
async def r09() -> dict:
    logged = capture_logs()
    db = prepare()
    plan = await aattempt(Partial.plan_indexes())
    create = await aattempt(Partial.check_indexes())
    return {"plan": plan, "check_indexes": create, "on_the_server": sorted(db.partial.index_information()),
            "log_warnings": logged}


@case("R10", "Managed dates and encoding")
async def r10() -> dict:
    db = prepare()
    n = await Note(title="a").create()
    out: dict[str, Any] = {"on_create": db.notes.find_one({"_id": n.id})}
    for name, op in (("document.update()", lambda: n.update(body="x")),
                       ("query.update()", lambda: Note.objects.filter(id=n.id).update(body="y")),
                       ("save()", lambda: n.save())):
        previous = db.notes.find_one({"_id": n.id})["updated_at"]
        await asyncio.sleep(0.005)
        r = await aattempt(op())
        changes = db.notes.find_one({"_id": n.id})["updated_at"] != previous
        out[name] = ("updates" if changes else "does NOT update") + " updated_at" + ("" if r[:2] == "ok" else f" ({r})")
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    m = await Note(title="g", created_at=local).create()
    out["time_-06:00_read"] = repr((await Note.objects.get(id=m.id)).created_at)
    return out


@case("R12", "Filter, sort, projection and count with an alias")
async def r12() -> dict:
    prepare()
    for i in range(6):
        await Note(title=f"n{i}", internal_tag="ab"[i % 2]).create()
    RECORDER.drain()
    q = Note.objects.filter(internal_tag="a")
    out: dict[str, Any] = {"filter_with_alias": [d.title for d in await q.sort("title", mongoz.Order.DESCENDING).limit(2)]}
    out["count"] = await q.count()
    out["commands"] = RECORDER.drain()
    return out


@case("R13", "find_one_and_update")
def r13() -> dict:
    return {"method": [m for m in (*dir(Document), *dir(type(Document.objects))) if "and_update" in m]
            or "not exposed; collection.driver is used"}


@case("R14", "Real transaction and rollback")
async def r14() -> dict:
    db = prepare()
    db.create_collection("plain")
    async with REGISTRY.driver.start_session() as s:
        try:
            async with await s.start_transaction():
                await Plain(title="with session").create(session=s)
                await Plain(title="forgot the session").create()
                raise RuntimeError("force rollback")
        except RuntimeError:
            pass
    return {"left_after_rollback": db.plain.distinct("title")}


if __name__ == "__main__":
    run_cases("mongoz", ["mongoz"])
