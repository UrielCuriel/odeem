"""R0 cases for PyMongo + Pydantic with a minimal layer of our own.

The layer below is the baseline that Odeem has to beat: what a few dozen lines of
our own achieve, with only the public API of Pydantic and PyMongo.
"""


import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Annotated, Any, Self

from bson import ObjectId
from pydantic import BaseModel, ConfigDict, Field, create_model
from pymongo import AsyncMongoClient, IndexModel, ReturnDocument

from common import RECORDER, RS_URI, SOLO_URI, aattempt, case, run_cases, attempt, clean

# --- start of our own layer -------------------------------------------------
_SCOPE: ContextVar[tuple[Any, Any] | None] = ContextVar("scope", default=None)


@asynccontextmanager
async def use(db: Any, session: Any = None) -> AsyncIterator[None]:
    token = _SCOPE.set((db, session))
    try:
        yield
    finally:
        _SCOPE.reset(token)


def bson(value: Any) -> Any:
    """Encodes models with aliases; leaves the types that BSON already knows untouched."""
    if isinstance(value, BaseModel):
        return {(f.alias or k): bson(getattr(value, k)) for k, f in type(value).model_fields.items()}
    if isinstance(value, Mapping):
        return {k: bson(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [bson(v) for v in value]
    return value


class Entity(BaseModel):
    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
    __collection__: str = ""

    id: Annotated[ObjectId, Field(alias="_id", default_factory=ObjectId)]

    @classmethod
    def path(cls, dotted: str) -> str:
        """Translates 'meta.rating' to BSON keys; fails if the field does not exist."""
        current: Any = cls
        parts = []
        for name in dotted.split("."):
            field = current.model_fields[name]
            parts.append(field.alias or name)
            current = field.annotation
        return ".".join(parts)

    @classmethod
    def where(cls, **equal: Any) -> dict[str, Any]:
        return {cls.path(k.replace("__", ".")): bson(v) for k, v in equal.items()}

    @classmethod
    def _col(cls) -> tuple[Any, Any]:
        scope = _SCOPE.get()
        if scope is None:
            raise RuntimeError(f"{cls.__name__}: no active scope")
        return scope[0][cls.__collection__], scope[1]

    async def insert(self) -> Self:
        col, s = self._col()
        await col.insert_one(bson(self), session=s)
        return self

    @classmethod
    async def search(cls, filter: dict[str, Any], **kw: Any) -> list[Self]:
        col, s = cls._col()
        return [cls.model_validate(d) async for d in col.find(filter, session=s, **kw)]

    @classmethod
    async def modify(cls, filter: dict[str, Any], changes: dict[str, Any], *,
                        after: bool = True, **kw: Any) -> Self | None:
        col, s = cls._col()
        d = await col.find_one_and_update(
            filter, {"$set": {cls.path(k): bson(v) for k, v in changes.items()}}, session=s,
            return_document=ReturnDocument.AFTER if after else ReturnDocument.BEFORE, **kw)
        return cls.model_validate(d) if d else None

    @classmethod
    def contract(cls, name: str, *fields: str, partial: bool = False) -> type[BaseModel]:
        defs: dict[str, Any] = {}
        for c in fields:
            f = cls.model_fields[c]
            type_ = Annotated[f.annotation, *f.metadata] if f.metadata else f.annotation
            defs[c] = (type_, None) if partial else (type_, f)
        return create_model(name, __config__=ConfigDict(extra="forbid"), **defs)
# --- end of our own layer ----------------------------------------------------


class Meta(BaseModel):
    source: str = "web"
    rating: int = 0


class Note(Entity):
    __collection__ = "notes"
    title: Annotated[str, Field(min_length=1, max_length=80)]
    body: str = ""
    internal_tag: Annotated[str, Field(alias="itag")] = "default"
    status: str = "new"
    meta: Meta = Meta()
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


CONTROL: Any = None
CLIENT: Any = None


def prepare() -> Any:
    global CONTROL, CLIENT
    CONTROL = clean()
    if CLIENT is None:
        CLIENT = AsyncMongoClient(RS_URI, event_listeners=[RECORDER], tz_aware=True)
    RECORDER.drain()
    return CONTROL["r0_a"]


@case("R01", "Complete model, valid/invalid, without MongoDB")
def r01() -> dict:
    return {"valid": attempt(lambda: Note(title="Hello")), "invalid": attempt(lambda: Note(title=""))}


@case("R02", "Public metadata without a connection")
def r02() -> dict:
    return {"path": Note.path("meta.rating"), "alias": Note.path("internal_tag"),
            "constraints": repr(Note.model_fields["title"].metadata)}


@case("R03", "Contracts with create_model")
def r03() -> dict:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    Create = Note.contract("NoteCreate", "title", "body")
    Patch = Note.contract("NotePatch", "title", "body", partial=True)
    app = FastAPI()

    @app.post("/notes")
    def create(n: Create) -> Any:  # type: ignore[valid-type]
        return n

    @app.patch("/notes")
    def patch(n: Patch) -> Any:  # type: ignore[valid-type]
        return n.model_dump(exclude_unset=True)

    c = TestClient(app)
    return {
        "inherited_constraint": c.post("/notes", json={"title": ""}).status_code,
        "internal_field_rejected": c.post("/notes", json={"title": "a", "internal_tag": "x"}).status_code,
        "patch_omitted": c.patch("/notes", json={"body": "b"}).json(),
        "patch_null_not_allowed": c.patch("/notes", json={"body": None}).status_code,
        "openapi": {k: sorted(v.get("properties", {})) for k, v in
                    c.get("/openapi.json").json()["components"]["schemas"].items() if "Error" not in k},
    }


@case("R04", "Same model in two databases at once")
async def r04() -> dict:
    prepare()

    async def write_in(b: str) -> None:
        async with use(CLIENT[b]):
            await asyncio.sleep(0)
            await Note(title=f"in {b}").insert()

    await asyncio.gather(*(write_in(b) for b in ("r0_a", "r0_b") * 5))
    return {"concurrent": {b: CONTROL[b].notes.distinct("title") for b in ("r0_a", "r0_b")},
            "without_scope": await aattempt(Note(title="x").insert())}


@case("R06", "Inspecting a filter without running it")
def r06() -> dict:
    return {"filter": attempt(lambda: Note.where(internal_tag="x", meta__rating=3)),
            "missing_field": attempt(lambda: Note.where(titel="a")),
            "value_of_wrong_type": attempt(lambda: Note.where(meta__rating="not int"))}


@case("R08", "Disjoint changes")
async def r08() -> dict:
    db = prepare()
    async with use(CLIENT["r0_a"]):
        n = await Note(title="t", body="b").insert()
        db.notes.update_one({"_id": n.id}, {"$set": {"other_service": 1}})
        await Note.modify(Note.where(id=n.id), {"title": "from A"})
        await Note.modify(Note.where(id=n.id), {"body": "from B"})
        d = db.notes.find_one({"_id": n.id})
        return {"final": {k: d[k] for k in ("title", "body", "other_service")},
                "deleted_document": await aattempt(Note.modify({"_id": ObjectId()}, {"title": "z"}))}


@case("R09", "Partial indexes with the same keys")
async def r09() -> dict:
    db = prepare()
    await CLIENT["r0_a"].partial.create_indexes([
        IndexModel([("code", 1)], name=f"code_{k}", unique=True, partialFilterExpression={"kind": k})
        for k in "ab"])
    return {"on_the_server": sorted(db.partial.index_information())}


@case("R12", "Filter, sort and count with an alias")
async def r12() -> dict:
    prepare()
    async with use(CLIENT["r0_a"]):
        for i in range(6):
            await Note(title=f"n{i}", internal_tag="ab"[i % 2]).insert()
        r = await Note.search(Note.where(internal_tag="a"), sort=[(Note.path("title"), -1)], limit=2)
        return {"titles": [x.title for x in r]}


@case("R13", "find_one_and_update and concurrent claiming")
async def r13() -> dict:
    prepare()
    async with use(CLIENT["r0_a"]):
        for i in range(10):
            await Note(title=f"n{i}").insert()
        r = await asyncio.gather(*(Note.modify(Note.where(status="new"), {"status": "taken"},
                                                  sort=[("title", 1)]) for _ in range(25)))
    ok = [n.title for n in r if n]
    return {"won": len(ok), "distinct": len(set(ok))}


@case("R14", "Transaction with the session in the scope")
async def r14() -> dict:
    db = prepare()
    db.create_collection("notes")
    base = CLIENT["r0_a"]
    async with CLIENT.start_session() as s:
        try:
            async with await s.start_transaction():
                async with use(base, s):
                    await Note(title="without passing a session").insert()
                    raise RuntimeError("force rollback")
        except RuntimeError:
            pass
    clean(SOLO_URI)
    solo = AsyncMongoClient(SOLO_URI)

    async def unsupported() -> None:
        async with solo.start_session() as s:
            async with await s.start_transaction(), use(solo["r0_a"], s):
                await Note(title="standalone").insert()

    out = {"left_after_rollback": db.notes.distinct("title"), "standalone": await aattempt(unsupported())}
    await solo.close()
    return out


if __name__ == "__main__":
    run_cases("pymongo_pydantic", ["fastapi"])
