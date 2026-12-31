"""R0 cases for LightODM (async API).

Its own connection comes from environment variables and requires a user and password.
This uses the documented extension: overriding get_async_collection().
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from lightodm import MongoBaseModel
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, ConfigDict, Field

from common import RECORDER, RS_URI, aattempt, case, run_cases, attempt, clean

BASE: ContextVar[str] = ContextVar("base", default="r0_a")
CONTROL: Any = None
CLIENT: Any = None


def now() -> datetime:
    return datetime.now(timezone.utc)


class Root(MongoBaseModel):
    """All the extension that several databases need: one ContextVar."""

    model_config = ConfigDict(populate_by_name=True)

    @classmethod
    async def get_async_collection(cls) -> Any:
        return CLIENT[BASE.get()][cls._get_collection_name()]


class Meta(BaseModel):
    source: str = "web"
    rating: int = 0


class Note(Root):
    title: Annotated[str, Field(min_length=1, max_length=80)]
    body: str = ""
    internal_tag: Annotated[str, Field(alias="itag")] = "default"
    info: Meta = Meta()
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)

    class Settings:
        name = "notes"


class Plain(Root):
    title: str
    body: str = ""

    class Settings:
        name = "plain"


class Secret(Root):
    title: str
    password_hash: Annotated[str, Field(exclude=True)] = "x"

    class Settings:
        name = "secrets"


class Unconfigured(MongoBaseModel):
    title: str

    class Settings:
        name = "plain"


def prepare() -> Any:
    global CONTROL, CLIENT
    CONTROL = clean()
    if CLIENT is None:
        CLIENT = AsyncIOMotorClient(RS_URI, event_listeners=[RECORDER], tz_aware=True)
    RECORDER.drain()
    return CONTROL["r0_a"]


@case("R01", "Complete model, valid/invalid, without MongoDB")
async def r01() -> dict:
    return {"valid": attempt(lambda: Note(title="Hello")), "invalid": attempt(lambda: Note(title="")),
            "type_of_the_id": type(Note(title="a").id).__name__,
            "operating_unconfigured": await aattempt(Unconfigured.afind({}))}


@case("R02", "Public metadata without a connection")
def r02() -> dict:
    return {"pydantic_fields": {k: (str(f.annotation), f.alias) for k, f in Note.model_fields.items()},
            "collection": Note.Settings.name, "indexes": "the concept does not exist"}


@case("R06", "Inspecting a filter/update without running it")
def r06() -> dict:
    return {"builder": "none: filters are MongoDB dictionaries",
            "Class.title": attempt(lambda: Note.title)}


@case("R03", "Contracts")
async def r03() -> dict:
    db = prepare()
    await Secret(title="s", password_hash="hash-real").asave()
    return {"contracts": "none; a normal Pydantic model",
            "Field(exclude=True)_en_bson": db.secrets.find_one()}


@case("R04", "Same model in two databases at once (with the ContextVar extension)")
async def r04() -> dict:
    prepare()

    async def write_in(b: str) -> None:
        BASE.set(b)
        await asyncio.sleep(0)
        await Plain(title=f"in {b}").asave()

    await asyncio.gather(*(write_in(b) for b in ("r0_a", "r0_b") * 5))
    return {"concurrent": {b: CONTROL[b].plain.distinct("title") for b in ("r0_a", "r0_b")},
            "out_of_the_box": "a single database per process (singleton and environment variables)"}


@case("R08", "Disjoint changes from two readers, and unknown fields")
async def r08() -> dict:
    db = prepare()
    n = Plain(title="t", body="b")
    await n.asave()
    db.plain.update_one({"_id": n.id}, {"$set": {"other_service": 1}})
    a, b = await Plain.aget(n.id), await Plain.aget(n.id)
    a.title, b.body = "from A", "from B"
    RECORDER.drain()
    await a.asave()
    cmd = RECORDER.drain()[0]
    await b.asave()
    out = {"save_command": cmd, "default_save": db.plain.find_one({"_id": n.id})}
    db.plain.delete_one({"_id": n.id})
    await b.asave()
    out["save_of_a_deleted_document"] = "reinserts it" if db.plain.find_one({"_id": n.id}) else "no"
    return out


@case("R10", "Dates and encoding")
async def r10() -> dict:
    db = prepare()
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    n = Note(title="a", created_at=local)
    await n.asave()
    previous = db.notes.find_one({"_id": n.id})["updated_at"]
    await n.asave()
    return {"save()": "does NOT update updated_at" if db.notes.find_one({"_id": n.id})["updated_at"] == previous
            else "updates updated_at",
            "time_-06:00_read": repr((await Note.aget(n.id)).created_at),
            "submodel_in_update": await aattempt(Note.aupdate_one({"_id": n.id}, {"$set": {"info": Meta()}}))}


@case("R12", "Filter, sort, projection and count with an alias")
async def r12() -> dict:
    prepare()
    await Note.ainsert_many([Note(title=f"n{i}", internal_tag="ab"[i % 2]) for i in range(6)])
    by_name = await Note.afind({"internal_tag": "a"})
    by_key = await Note.afind({"itag": "a"}, sort=[("title", -1)], limit=2)
    return {"filter_by_python_name": len(by_name), "filter_by_bson_key": [d.title for d in by_key],
            "count": await Note.acount({"itag": "a"}),
            "partial_projection": await aattempt(Note.afind({}, projection={"body": 1}))}


@case("R13", "find_one_and_update")
def r13() -> dict:
    return {"method": [m for m in dir(MongoBaseModel) if "and_update" in m] or "does not exist; the raw collection is used"}


@case("R14", "Transactions")
async def r14() -> dict:
    prepare()
    async with await CLIENT.start_session() as s:
        return {"asave(session=)": await aattempt(_with_session(s))}


async def _with_session(s: Any) -> Any:
    return await Plain(title="x").asave(session=s)


if __name__ == "__main__":
    run_cases("lightodm", ["lightodm", "motor"])
