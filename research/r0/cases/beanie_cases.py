"""R0 cases for Beanie 2.x and 3.x (same script; public API only)."""

from __future__ import annotations

import asyncio
import warnings
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

import beanie
from beanie import (
    Document,
    Indexed,
    Insert,
    Link,
    PydanticObjectId,
    Replace,
    Save,
    SaveChanges,
    Update,
    before_event,
    init_beanie,
)
from beanie.odm.operators.update.general import Inc, Set
from beanie.odm.queries.update import UpdateResponse
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, AsyncMongoClient, IndexModel

from common import RECORDER, RS_URI, SOLO_URI, aattempt, capture_logs, case, run_cases, attempt, clean

warnings.simplefilter("ignore", DeprecationWarning)
V3 = int(beanie.__version__.split(".")[0]) >= 3


def now() -> datetime:
    return datetime.now(timezone.utc)


class Meta(BaseModel):
    source: str = "web"
    rating: int = 0


class Tag(Document):
    label: str

    class Settings:
        name = "tags"


class Note(Document):
    title: Annotated[str, Field(min_length=1, max_length=80)]
    body: str = ""
    internal_tag: Annotated[str, Field(alias="itag")] = "default"
    status: str = "new"
    meta: Meta = Meta()
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)

    model_config = ConfigDict(populate_by_name=True)

    @before_event([Insert, Replace, Save, SaveChanges, Update])
    def touch(self) -> None:
        self.updated_at = now()

    class Settings:
        name = "notes"


class Plain(Document):
    """Without hooks: isolates the behaviour of save() itself."""

    title: str
    body: str = ""

    class Settings:
        name = "plain"


class Tracked(Document):
    title: str
    body: str = ""
    meta: Meta = Meta()

    class Settings:
        name = "tracked"
        use_state_management = True


class Revised(Document):
    title: str
    body: str = ""

    class Settings:
        name = "revised"
        use_revision = True


class Linked(Document):
    title: str
    tag: Link[Tag]

    class Settings:
        name = "linked"


class Secret(Document):
    title: str
    password_hash: Annotated[str, Field(exclude=True)] = "x"

    class Settings:
        name = "secrets"


class Partial(Document):
    kind: str
    code: str

    class Settings:
        name = "partial"
        indexes = [
            IndexModel([("code", 1)], name="code_a", unique=True,
                       partialFilterExpression={"kind": "a"}),
            IndexModel([("code", 1)], name="code_b", unique=True,
                       partialFilterExpression={"kind": "b"}),
        ]


class Ordered(Document):
    a: int = 0
    b: int = 0

    class Settings:
        name = "ordered"
        indexes = [
            IndexModel([("a", ASCENDING), ("b", ASCENDING)], name="ab"),
            IndexModel([("b", ASCENDING), ("a", ASCENDING)], name="ba"),
            IndexModel([("a", ASCENDING), ("b", DESCENDING)], name="a_bdesc"),
        ]


class Mail(Document):
    email: Annotated[str, Indexed(unique=True)]

    class Settings:
        name = "mail"


MODELS = [Tag, Note, Plain, Tracked, Revised, Linked, Secret, Mail]
CONTROL = None
CLIENT: AsyncMongoClient | None = None


async def prepare(base: str = "r0_a") -> Any:
    global CONTROL, CLIENT
    CONTROL = clean()
    if CLIENT is None:
        CLIENT = AsyncMongoClient(RS_URI, event_listeners=[RECORDER], tz_aware=True)
    await init_beanie(database=CLIENT[base], document_models=MODELS)
    RECORDER.drain()
    return CONTROL[base]


@case("R01", "Complete model, valid/invalid, without MongoDB")
def r01() -> dict:
    return {
        "valid_without_init": attempt(lambda: Note(title="Hello")),
        "invalid_without_init": attempt(lambda: Note(title="")),
        "with_Link_without_init": attempt(lambda: Linked(title="x", tag=PydanticObjectId())),
        "model_validate_without_init": attempt(lambda: Note.model_validate({"title": "a"})),
    }


@case("R02", "Public metadata without a connection")
def r02() -> dict:
    return {
        "pydantic_fields": {k: (str(f.annotation), f.alias) for k, f in Note.model_fields.items()},
        "Class.title_without_init": attempt(lambda: Note.title),
        "get_settings_without_init": attempt(lambda: Note.get_settings()),
        "get_collection_name_without_init": attempt(lambda: Note.get_collection_name()),
        "link_fields_without_init": attempt(lambda: Linked.get_link_fields()),
        "raw_Settings.indexes": attempt(lambda: [i.document for i in Partial.Settings.indexes]),
    }


@case("R06", "Inspecting a filter/update without running it")
async def r06() -> dict:
    out = {"filter_without_init": attempt(lambda: Note.find(Note.title == "a").get_filter_query())}
    await prepare()
    q = Note.find(Note.internal_tag == "x", Note.meta.rating > 3)
    out["filter_with_init"] = attempt(q.get_filter_query)
    u = Note.find(Note.title == "a").update(Set({Note.internal_tag: "z"}))
    out["update_with_init"] = attempt(lambda: u.update_query)
    out["commands_sent"] = RECORDER.drain()
    out["value_of_wrong_type"] = attempt(
        Note.find(Note.meta.rating > "not an int").get_filter_query)
    out["missing_field"] = attempt(lambda: Note.find(Note.titel == "a"))
    out["missing_nested_field"] = attempt(
        lambda: Note.find(Note.meta.ratign == 1).get_filter_query())
    return out


@case("R03", "Contracts: model as input and output in FastAPI")
async def r03() -> dict:
    await prepare()
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.post("/notes", response_model=Note)
    def create(n: Note) -> Any:
        return n

    c = TestClient(app)
    r = c.post("/notes", json={"title": "a", "itag": "injected", "_id": "5f" * 12,
                               "created_at": "2000-01-01T00:00:00Z", "extra": 1})
    schemas = c.get("/openapi.json").json()["components"]["schemas"]
    s = await Secret(title="s", password_hash="hash-real").insert()
    return {
        "status_with_id_internal_and_extra": r.status_code,
        "response": r.json(),
        "fields_in_openapi": {k: sorted(v.get("properties", {})) for k, v in schemas.items()
                              if "Error" not in k},
        "Field(exclude=True)_en_bson": CONTROL["r0_a"].secrets.find_one({"_id": s.id}),
    }


@case("R04", "Same model in two databases at once")
async def r04() -> dict:
    await prepare("r0_a")
    before = Plain.get_pymongo_collection().full_name
    out: dict[str, Any] = {"after_init_a": before}
    await init_beanie(database=CLIENT["r0_b"], document_models=MODELS)
    out["after_init_b"] = Plain.get_pymongo_collection().full_name
    if V3:
        from beanie import Database

        async def write_in(base: str) -> None:
            async with Database(CLIENT[base]):
                await asyncio.sleep(0)
                await Plain(title=f"in {base}").insert()

        await asyncio.gather(*(write_in(b) for b in ("r0_a", "r0_b") * 5))
        out["concurrent"] = {b: CONTROL[b].plain.distinct("title") for b in ("r0_a", "r0_b")}
        await Plain(title="without a block").insert()
        out["without_a_block_writes_to"] = [
            b for b in ("r0_a", "r0_b") if CONTROL[b].plain.count_documents({"title": "without a block"})]
        async with Database(CLIENT["r0_a"]):
            q = Plain.find(Plain.title != "without a block")
        out["query_built_in_a_run_outside"] = sorted({d.title for d in await q.to_list()})

        async def unregistered() -> Any:
            async with Database(CLIENT["r0_c"]):
                return await Plain.find().to_list()

        out["unregistered_database"] = await aattempt(unregistered())

        async def child() -> str:
            await asyncio.sleep(0.05)
            await Plain(title="late task").insert()
            return next(b for b in ("r0_a", "r0_b")
                        if CONTROL[b].plain.count_documents({"title": "late task"}))

        async with Database(CLIENT["r0_a"]):
            t = asyncio.create_task(child())
        out["child_task_after_the_block_closes_writes_to"] = await aattempt(t)
    else:
        sub = type("PlainB", (Plain,), {"__module__": __name__})
        out["workaround"] = f"one subclass per database ({sub.__name__}), registered with another init_beanie"
    return out


@case("R07", "Two chained sets and a parent/child conflict")
async def r07() -> dict:
    db = await prepare()
    n = await Plain(title="t0", body="b0").insert()
    out: dict[str, Any] = {}
    RECORDER.drain()
    await Plain.find_one(Plain.id == n.id).update(Set({Plain.title: "t1"}), Set({Plain.body: "b1"}))
    out["two_Set_in_one_call"] = {
        "update": RECORDER.drain()[0]["updates"][0]["u"], "final": db.plain.find_one({"_id": n.id})}
    await Plain.find_one(Plain.id == n.id).set({Plain.title: "t2"}).set({Plain.body: "b2"})
    out["set().set()"] = {
        "update": RECORDER.drain()[0]["updates"][0]["u"], "final": db.plain.find_one({"_id": n.id})}
    m = await Note(title="p").insert()
    RECORDER.drain()
    out["parent_and_child"] = await aattempt(Note.find_one(Note.id == m.id).update(
        Set({Note.meta: Meta(source="x"), Note.meta.rating: 5})))
    out["parent_and_child_reached_the_server"] = bool(RECORDER.drain())
    return out


@case("R08", "Disjoint changes from two readers, and unknown fields")
async def r08() -> dict:
    db = await prepare()
    out: dict[str, Any] = {}
    n = await Plain(title="t", body="b").insert()
    db.plain.update_one({"_id": n.id}, {"$set": {"other_service": 1}})
    a, b = await Plain.get(n.id), await Plain.get(n.id)
    a.title, b.body = "from A", "from B"
    RECORDER.drain()
    await a.save()
    out["save_command"] = RECORDER.drain()[0]
    await b.save()
    out["default_save"] = db.plain.find_one({"_id": n.id})
    db.plain.update_one({"_id": n.id}, {"$set": {"other_service": 1}})
    r = await Plain.get(n.id)
    await r.replace()
    out["replace_keeps_unknown_fields"] = "other_service" in db.plain.find_one({"_id": n.id})
    k = await Tracked(title="t", body="b").insert()
    a, b = await Tracked.get(k.id), await Tracked.get(k.id)
    a.title, b.body = "from A", "from B"
    RECORDER.drain()
    await a.save_changes()
    out["save_changes_command"] = RECORDER.drain()[0]
    await b.save_changes()
    out["save_changes_with_state_management"] = db.tracked.find_one({"_id": k.id})
    a, b = await Tracked.get(k.id), await Tracked.get(k.id)
    a.meta.source, b.meta.rating = "A", 9
    await a.save_changes()
    await b.save_changes()
    out["save_changes_nested_disjoint"] = db.tracked.find_one({"_id": k.id})["meta"]
    v = await Revised(title="t").insert()
    a, b = await Revised.get(v.id), await Revised.get(v.id)
    a.title, b.body = "A", "B"
    await a.save()
    out["use_revision_second_save"] = await aattempt(b.save())
    out["save_of_a_deleted_document"] = None
    z = await Plain(title="deleted").insert()
    db.plain.delete_one({"_id": z.id})
    await z.save()
    out["save_of_a_deleted_document"] = (
        "reinserts it" if db.plain.find_one({"_id": z.id}) else "does not reinsert it")
    return out


@case("R09", "Partial indexes with the same keys")
async def r09() -> dict:
    logged = capture_logs()
    await prepare()
    out: dict[str, Any] = {}
    for model in (Partial, Ordered):
        out[model.__name__] = {
            "declared": [i.document["name"] for i in model.Settings.indexes],
            "init": await aattempt(init_beanie(database=CLIENT["r0_a"], document_models=[model])),
        }
        col = CONTROL["r0_a"][model.Settings.name]
        out[model.__name__]["on_the_server"] = sorted(col.index_information())
    CONTROL["r0_a"].drop_collection("mail")
    CONTROL["r0_a"].mail.create_index("email", name="email_1")
    out["same_name_other_options"] = await aattempt(
        init_beanie(database=CLIENT["r0_a"], document_models=[Mail]))
    out["log_warnings"] = [str(a)[:300] for a in logged]
    return out


@case("R10", "Managed dates and encoding")
async def r10() -> dict:
    db = await prepare()
    n = await Note(title="a").insert()
    base = db.notes.find_one({"_id": n.id})["updated_at"]
    out: dict[str, Any] = {}

    async def changes(name: str, coro: Any) -> None:
        previous = db.notes.find_one({"_id": n.id})["updated_at"]
        await asyncio.sleep(0.005)
        r = await aattempt(coro)
        out[name] = ("updates updated_at" if db.notes.find_one({"_id": n.id})["updated_at"] != previous
                       else "does NOT update updated_at") + ("" if r.startswith("ok") else f" ({r})")

    async def save() -> None:
        n.body = "x"
        await n.save()

    await changes("save()", save())
    await changes("document.set()", n.set({Note.body: "y"}))
    await changes("query.update()", Note.find_one(Note.id == n.id).update(Set({Note.body: "z"})))
    await changes("find_many.update()", Note.find(Note.id == n.id).update(Set({Note.body: "z2"})))
    out["type_in_bson"] = type(base).__name__
    naive = datetime(2026, 1, 1, 12, 0, 0, 123456)
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    m = await Note(title="f", created_at=naive, updated_at=naive).insert()
    out["naive_with_microseconds_read"] = repr((await Note.get(m.id)).created_at)
    m2 = await Note(title="g", created_at=local).insert()
    out["time_-06:00_read"] = repr((await Note.get(m2.id)).created_at)
    await Note.find_one(Note.id == n.id).update({"$set": {"meta": Meta(source="raw", rating=2)}})
    out["submodel_in_raw_odm_update"] = db.notes.find_one({"_id": n.id})["meta"]
    out["submodel_in_raw_collection"] = await aattempt(
        Note.get_pymongo_collection().update_one({"_id": n.id}, {"$set": {"meta": Meta()}}))
    return out


@case("R11", "Reference by id without implicit loading")
async def r11() -> dict:
    db = await prepare()
    t = await Tag(label="x").insert()
    ids = [(await Linked(title=str(i), tag=t).insert()).id for i in range(3)]
    out: dict[str, Any] = {"bson": db.linked.find_one({"_id": ids[0]})}
    RECORDER.drain()
    docs = await Linked.find().to_list()
    out["queries_when_reading_3"] = len(RECORDER.drain())
    out["type_without_fetch"] = type(docs[0].tag).__name__
    docs = await Linked.find(fetch_links=True).to_list()
    out["commands_with_fetch_links"] = [next(iter(c)) for c in RECORDER.drain()]
    out["type_with_fetch"] = type(docs[0].tag).__name__
    db.tags.delete_many({})
    d = await aattempt(Linked.find(fetch_links=True).to_list())
    out["fetch_links_with_orphan_reference"] = d
    return out


@case("R12", "Filter, sort, projection and count with an alias")
async def r12() -> dict:
    await prepare()
    await Note.insert_many([Note(title=f"n{i}", internal_tag="ab"[i % 2]) for i in range(6)])
    RECORDER.drain()
    q = Note.find(Note.internal_tag == "a").sort(-Note.title).limit(2)
    docs = await q.to_list()
    n = await q.count()

    class View(BaseModel):
        title: str
        internal_tag: Annotated[str, Field(alias="itag")]

    p = await Note.find(Note.internal_tag == "a").project(View).sort("+title").to_list()
    return {
        "titles": [d.title for d in docs], "count_with_limit_2": n,
        "projection": [repr(x) for x in p[:1]],
        "sort_by_python_name": [
            d.title for d in await Note.find().sort("-internal_tag", "+title").to_list()],
        "commands": RECORDER.drain(),
    }


@case("R13", "find_one_and_update and concurrent claiming")
async def r13() -> dict:
    await prepare()
    await Note.insert_many([Note(title=f"n{i}") for i in range(10)])
    RECORDER.drain()

    async def claim() -> Any:
        return await Note.find_one(Note.status == "new").update(
            Set({Note.status: "taken"}), response_type=UpdateResponse.NEW_DOCUMENT)

    r = await asyncio.gather(*(claim() for _ in range(25)))
    ok = [d.title for d in r if d is not None]
    cmds = RECORDER.drain()
    before = await Note.find_one(Note.title == "n0").update(
        Inc({Note.meta.rating: 1}), response_type=UpdateResponse.OLD_DOCUMENT)
    out = {
        "commands": sorted({next(iter(c)) for c in cmds}), "sent": len(cmds),
        "won": len(ok), "distinct": len(set(ok)), "without_a_document": r.count(None),
        "returns_before": before.meta.rating,
    }
    RECORDER.drain()
    out["with_sort"] = await aattempt(
        Note.find(Note.status == "taken").sort("-title").first_or_none())
    return out


@case("R14", "Real transaction, rollback and a server without support")
async def r14() -> dict:
    db = await prepare()
    db.create_collection("plain") if "plain" not in db.list_collection_names() else None
    out: dict[str, Any] = {}
    async with CLIENT.start_session() as s:
        try:
            async with await s.start_transaction():
                await Plain(title="with session").insert(session=s)
                await Plain(title="forgot the session").insert()
                raise RuntimeError("force rollback")
        except RuntimeError:
            pass
    out["left_after_rollback"] = db.plain.distinct("title")
    solo = AsyncMongoClient(SOLO_URI)
    clean(SOLO_URI)
    await init_beanie(database=solo["r0_a"], document_models=[Plain])

    async def unsupported() -> None:
        async with solo.start_session() as s:
            async with await s.start_transaction():
                await Plain(title="standalone").insert(session=s)

    out["standalone"] = await aattempt(unsupported())
    await solo.close()
    return out


if __name__ == "__main__":
    run_cases("beanie3" if V3 else "beanie2", ["beanie", "beanie-core", "fastapi", "lazy-model"])
