"""P5: filtros externos declarados (A16 y A17)."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Any

import pytest
from bson import ObjectId
from fastapi import FastAPI, Query
from httpx import ASGITransport, AsyncClient
from models import Author, Note, NoteCreate, Tag
from odeem import (
    Attr,
    Contract,
    Id,
    Model,
    NotPersisted,
    OdeemContext,
    Page,
    Ref,
    default,
)
from odeem.errors import InvalidQueryError
from odeem_filters import Filters, InvalidFilterError, PagedFilters, filter_by, sort_by
from pydantic import Field, StringConstraints, ValidationError


class Color(Enum):
    RED = "red"


class Item(Model, collection="items"):
    id: Attr[str]
    code: Attr[str]
    count: Attr[int]
    price: Attr[float]
    color: Attr[Color]
    tag: Attr[Ref[Tag] | None] = default(None)
    codes: Attr[list[str]]


class ItemFilters(Filters[Item]):
    code: str = filter_by(Item.code.eq)
    count: int = filter_by(Item.count.gte)
    color: Color = filter_by(Item.color.ne)
    tag: Ref[Tag] = filter_by(Item.tag.eq)
    any_code: list[str] = filter_by(Item.code.in_, max_values=2)
    has: str = filter_by(Item.codes.contains)


class NoteFilters(PagedFilters[Note]):
    size: Annotated[int, Field(ge=1, le=50)] = 2
    id: Id = filter_by(Note.id.eq)
    title: Annotated[str, StringConstraints(max_length=10)] = filter_by(Note.title.eq)
    since: Annotated[datetime, Field(alias="from")] = filter_by(Note.created_at.gte)
    until: datetime = filter_by(Note.created_at.lt)
    author: str = filter_by(Note.author.at(Author.name).eq)
    tag: list[str] = filter_by(Note.title.in_)
    sort: str = sort_by(Note.created_at.desc(), Note.title.asc(), Note.title.desc())


class NoteRow(Contract[Note]):
    title: str
    created_at: datetime


def compiled(filters: Filters[Any], model: type[Model] = Note) -> dict[str, Any]:
    return filters.apply(model.find()).compile().filter


# --------------------------------------------------------------------------- conversion


def test_values_are_converted_by_the_field_type() -> None:
    """A16: el mismo texto da un valor distinto según el campo, no según su aspecto."""
    text = "0" * 24
    assert compiled(ItemFilters.model_validate({"code": text}), Item) == {"code": {"$eq": text}}
    assert compiled(NoteFilters.model_validate({"id": text})) == {"_id": {"$eq": ObjectId(text)}}
    assert compiled(ItemFilters.model_validate({"count": "-5"}), Item) == {"count": {"$gte": -5}}
    assert compiled(ItemFilters.model_validate({"code": "5"}), Item) == {"code": {"$eq": "5"}}
    assert compiled(ItemFilters.model_validate({"color": "red"}), Item) == {"color": {"$ne": "red"}}
    assert compiled(ItemFilters.model_validate({"tag": "x"}), Item) == {"tag": {"$eq": "x"}}
    assert compiled(NoteFilters.model_validate({"until": "2026-01-01T02:00:00+02:00"})) == {
        "created_at": {"$lt": datetime(2026, 1, 1, tzinfo=UTC)}
    }


def test_bson_names_and_combination() -> None:
    filters = NoteFilters.model_validate({"title": "a", "author": "Ada"})
    assert compiled(filters) == {"$and": [{"t": {"$eq": "a"}}, {"author.n": {"$eq": "Ada"}}]}
    assert compiled(NoteFilters()) == {}


def test_operators_from_the_client_stay_values() -> None:
    hostile = '{"$ne": null}'
    assert compiled(NoteFilters(author=hostile)) == {"author.n": {"$eq": hostile}}
    with pytest.raises(ValidationError):
        NoteFilters.model_validate({"author": {"$ne": None}})


@pytest.mark.parametrize(
    "data",
    [
        {"count": 2**63},
        {"count": "x"},
        {"color": "blue"},
        {"any_code": ["a", "b", "c"]},
        {"price": 1},
        {"$where": "1"},
        {"code": None},
    ],
)
def test_invalid_input_fails_when_validating(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ItemFilters.model_validate(data)


@pytest.mark.parametrize(
    "data",
    [
        {"until": "2026-01-01"},
        {"until": "0001-01-01T00:00:00+14:00"},
        {"title": "a" * 11},
        {"tag": ["a"] * 101},
        {"sort": "body"},
        {"sort": "-title,body"},
        {"size": 51},
        {"size": 0},
        {"select": "internal_tag"},
        {"include": "author"},
    ],
)
def test_policy_rejects_what_is_not_declared(data: dict[str, Any]) -> None:
    """A17: tampoco hay forma de pedir otra proyección o un include."""
    with pytest.raises(ValidationError):
        NoteFilters.model_validate(data)


def test_order() -> None:
    query = Note.find()
    assert NoteFilters().apply(query).compile().sort == (("created_at", -1),)
    assert NoteFilters(sort="-title").apply(query).compile().sort == (("t", -1),)
    pinned = NoteFilters(sort="title").apply(query.sort(Note.views.desc()))
    assert pinned.compile().sort == (("views", -1), ("t", 1))


def test_filters_only_narrow_the_query() -> None:
    mine = Note.find().where(Note.title.eq("mine"))
    assert NoteFilters(title="other").apply(mine).compile().filter == {
        "$and": [{"t": {"$eq": "mine"}}, {"t": {"$eq": "other"}}]
    }
    # El mismo predicado sirve para otras operaciones.
    delete = Note.delete().where(*NoteFilters(title="a").predicates())
    assert delete.compile().filter == {"t": {"$eq": "a"}}


def test_wrong_model_is_rejected() -> None:
    with pytest.raises(InvalidQueryError):
        ItemFilters(code="a").apply(Note.find())  # type: ignore[arg-type]


def test_omitted_parameters() -> None:
    with pytest.raises(AttributeError):
        _ = NoteFilters().title
    assert "title" not in NoteFilters().model_dump()


def test_defaults_sent_as_input() -> None:
    """Versiones de FastAPI como la 0.140 pasan una copia del valor de lo que falta."""
    defaults = {
        n: deepcopy(f.get_default(call_default_factory=True))
        for n, f in NoteFilters.model_fields.items()
    }
    assert compiled(NoteFilters.model_validate(defaults | {"title": "a"})) == {"t": {"$eq": "a"}}


# --------------------------------------------------------------------------- declaration


def declare(annotation: Any, value: Any, base: Any = Filters[Note], name: str = "p") -> None:
    type("Bad", (base,), {"__annotations__": {name: annotation}, name: value})


@pytest.mark.parametrize(
    ("annotation", "value", "message"),
    [
        (int, lambda: filter_by(Note.title.eq), "type does not match"),
        (str, lambda: filter_by(Note.title.in_), "needs a list"),
        (list[int], lambda: filter_by(Note.title.in_), "type does not match"),
        (str, lambda: filter_by(Item.code.eq), "does not belong"),
        (str, lambda: filter_by(Note.internal_tag.eq), "internal"),
        (str, lambda: filter_by(Note.author.at(Author.email).eq), "internal"),
        (Author, lambda: filter_by(Note.author.eq), "embedded"),
        (str, lambda: filter_by(Note.title.eq, max_values=3), "max_values"),
        (str, lambda: filter_by(lambda v: Note.title.eq(v)), "takes a condition"),
        (str, lambda: filter_by(Note.title.at), "takes a condition"),
        (str, lambda: sort_by(Note.internal_tag.asc()), "internal"),
        (str, lambda: sort_by(), "at least one"),
        (int, lambda: sort_by(Note.title.asc()), "needs the type str"),
        (str, lambda: sort_by(Note.title.asc(), Note.title.asc()), "repeated"),
        (str, lambda: "a", "no effect"),
    ],
)
def test_invalid_declarations(annotation: Any, value: Any, message: str) -> None:
    with pytest.raises(InvalidFilterError, match=message):
        declare(annotation, value())


def test_invalid_paged_declarations() -> None:
    with pytest.raises(InvalidFilterError, match="single scalar type"):
        declare(str, sort_by(Note.tags.asc()), PagedFilters[Note])
    with pytest.raises(InvalidFilterError, match="reserved"):
        declare(str, filter_by(Note.title.eq), PagedFilters[Note], "page")
    with pytest.raises(InvalidFilterError, match="only one"):
        declare(str, sort_by(Note.title.asc()), NoteFilters)


def test_inheritance_and_application_parameters() -> None:
    class Narrow(NoteFilters):
        title: str = filter_by(Note.body.eq)
        locale: Annotated[str, NotPersisted()] = "es"

    filters = Narrow(title="a" * 20, author="b", locale="en")
    assert compiled(filters)["$and"] == [{"author.n": {"$eq": "b"}}, {"body": {"$eq": "a" * 20}}]
    assert compiled(NoteFilters(title="a")) == {"t": {"$eq": "a"}}


# --------------------------------------------------------------------------- HTTP

app = FastAPI()


@app.get("/notes", response_model=Page[NoteRow])
async def notes(filters: Annotated[NoteFilters, Query()]) -> Page[NoteRow]:
    return await filters.page(Note.find().select(NoteRow))


@app.get("/filter")
async def only_filter(filters: Annotated[NoteFilters, Query()]) -> str:
    return str(compiled(filters))


async def test_query_string_and_openapi() -> None:
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:
        ok = await http.get("/filter?tag=a&tag=b&from=2026-01-01T00:00:00Z")
        assert ok.status_code == 200
        assert "{'t': {'$in': ['a', 'b']}}" in ok.json() and "'created_at': {'$gte'" in ok.json()
        assert (await http.get("/filter")).json() == "{}"
        for bad in ("until=2026-01-01", "title[$ne]=a", "sort=body", "internal_tag=a", "size=51"):
            assert (await http.get(f"/filter?{bad}")).status_code == 422, bad

        spec = (await http.get("/openapi.json")).json()
        parameters = {p["name"]: p for p in spec["paths"]["/notes"]["get"]["parameters"]}
        assert parameters.keys() == {
            "size", "after", "id", "title", "from", "until", "author", "tag", "sort",
        }  # fmt: skip
        assert not any(p["required"] for p in parameters.values())
        assert parameters["sort"]["schema"]["enum"] == ["-created_at", "title", "-title"]
        assert parameters["size"]["schema"]["maximum"] == 50
        assert parameters["title"]["schema"]["maxLength"] == 10
        assert parameters["from"]["schema"]["format"] == "date-time"
        assert "default" not in parameters["title"]["schema"]


async def test_pages_against_mongodb(db: OdeemContext) -> None:
    async with db:
        for title in ("a", "b", "c", "d"):
            await Note.insert(NoteCreate(title=title, body=""))
            await asyncio.sleep(0.002)
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:
            url = "/notes?tag=a&tag=b&tag=d&sort=-title"
            first = (await http.get(url)).json()
            assert [n["title"] for n in first["items"]] == ["d", "b"]
            assert first["items"][0].keys() == {"title", "created_at"}
            second = (await http.get(f"{url}&after={first['next']}")).json()
            assert [n["title"] for n in second["items"]] == ["a"] and second["next"] is None
            since = first["items"][0]["created_at"]
            recent = (await http.get(f"/notes?from={since}")).json()
            assert [n["title"] for n in recent["items"]] == ["d"]
