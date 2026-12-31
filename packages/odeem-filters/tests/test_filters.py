"""P5: external filters, a JSON document that any client sends (A16 and A17)."""

import asyncio
import json
from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Any, Literal

import pytest
from bson import ObjectId
from fastapi import FastAPI, Query
from httpx import ASGITransport, AsyncClient
from models import Author, Note, NoteCreate, Tag
from odeem import (
    Attr,
    Contract,
    Embedded,
    Internal,
    Model,
    OdeemContext,
    Page,
    Ref,
    default,
    default_factory,
)
from odeem.errors import InvalidQueryError
from odeem_filters import Filters, InvalidFilterError, PagedFilters, filter_by, sort_by
from pydantic import Field, ValidationError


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
    readers: Attr[set[str]] = default_factory(set[str])


class ItemFilters(Filters[Item]):
    code = filter_by(Item.code.eq, Item.code.in_, max_values=2)
    count = filter_by(Item.count.gte)
    color = filter_by(Item.color.ne)
    tag = filter_by(Item.tag.eq, Item.tag.gt, Item.tag.in_)
    codes = filter_by(Item.codes.contains)
    readers = filter_by(Item.readers.contains)


class NoteFilters(PagedFilters[Note]):
    size: Annotated[int, Field(ge=1, le=50)] = 2
    note_id = filter_by(Note.id.eq, name="id")
    title = filter_by(Note.title.eq, Note.title.in_)
    created_at = filter_by(Note.created_at.gte, Note.created_at.lt)
    author = filter_by(Note.author.at(Author.name).eq)
    sort = sort_by(Note.created_at.desc(), Note.title.asc(), Note.title.desc())


class NoteRow(Contract[Note]):
    title: str
    created_at: datetime


def where(value: Any, filters: Any = NoteFilters, model: type[Model] = Note) -> dict[str, Any]:
    """MongoDB filter of a `where` that arrives as JSON."""
    parsed = filters.model_validate_json(json.dumps({"where": value}))
    return parsed.apply(model.find()).compile().filter


# --------------------------------------------------------------------------- conversion


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ({"code": {"eq": "0" * 24}}, {"code": {"$eq": "0" * 24}}),
        ({"code": "a"}, {"code": {"$eq": "a"}}),
        ({"tag": None}, {"tag": {"$eq": None}}),
        ({"count": {"gte": -5}}, {"count": {"$gte": -5}}),
        ({"color": {"ne": "red"}}, {"color": {"$ne": "red"}}),
        ({"tag": {"eq": "x"}}, {"tag": {"$eq": "x"}}),
        ({"tag": {"eq": None}}, {"tag": {"$eq": None}}),
        ({"tag": {"in": ["x", None]}}, {"tag": {"$in": ["x", None]}}),
        ({"codes": {"contains": "a"}}, {"codes": {"$elemMatch": {"$eq": "a"}}}),
        ({"readers": {"contains": "a"}}, {"readers": {"$elemMatch": {"$eq": "a"}}}),
    ],
)
def test_values_are_converted_by_the_field_type(condition: Any, expected: Any) -> None:
    """A16: each value is converted by its field, not by how it looks."""
    assert where(condition, ItemFilters, Item) == expected


def test_bson_names_ids_and_dates() -> None:
    assert where({"id": {"eq": "0" * 24}}) == {"_id": {"$eq": ObjectId("0" * 24)}}
    assert where({"title": {"eq": "a"}, "author": {"eq": "Ada"}}) == {
        "$and": [{"t": {"$eq": "a"}}, {"author.n": {"$eq": "Ada"}}]
    }
    assert where({"created_at": {"lt": "2026-01-01T02:00:00+02:00"}}) == {
        "created_at": {"$lt": datetime(2026, 1, 1, tzinfo=UTC)}
    }
    assert where({}) == {}


def test_groups() -> None:
    a, b = {"title": {"eq": "a"}}, {"author": {"eq": "b"}}
    mongo_a, mongo_b = {"t": {"$eq": "a"}}, {"author.n": {"$eq": "b"}}
    assert where({"or": [a, b]}) == {"$or": [mongo_a, mongo_b]}
    assert where({"or": [a]}) == mongo_a
    assert where({"and": [{"or": [a, b]}, {"or": [b, a]}]}) == {
        "$and": [{"$or": [mongo_a, mongo_b]}, {"$or": [mongo_b, mongo_a]}]
    }
    assert where({"not": a | b}) == {"$nor": [{"$and": [mongo_a, mongo_b]}]}
    assert where({"or": [a | b, a]}) == {"$or": [{"$and": [mongo_a, mongo_b]}, mongo_a]}


@pytest.mark.parametrize(
    "condition",
    [
        {"count": {"gte": 2**63}},
        {"count": {"gte": "x"}},
        {"count": {"lte": 1}},
        {"count": 1},
        {"code": 1},
        {"code": ["a"]},
        {"count": {"gte": None}},
        {"tag": {"gt": None}},
        {"color": {"ne": "blue"}},
        {"code": {"in": ["a", "b", "c"]}},
        {"code": {"eq": {"$ne": None}}},
        {"code": {"$ne": "a"}},
        {"code": {}},
        {"price": {"eq": 1}},
        {"$where": "1"},
        {"or": []},
        {"or": [{}]},
        {"not": {}},
        [],
        None,
    ],
)
def test_invalid_conditions(condition: Any) -> None:
    with pytest.raises(ValidationError):
        where(condition, ItemFilters, Item)


@pytest.mark.parametrize(
    "document",
    [
        {"where": {"created_at": {"lt": "2026-01-01"}}},
        {"where": {"created_at": {"lt": "0001-01-01T00:00:00+14:00"}}},
        {"where": {"title": {"in": ["a"] * 101}}},
        {"where": {"internal_tag": {"eq": "a"}}},
        {"sort": ["body"]},
        {"sort": "title"},
        {"sort": []},
        {"sort": ["title", "-created_at"]},
        {"size": 51},
        {"size": 0},
        {"select": ["internal_tag"]},
        {"include": "author"},
    ],
)
def test_policy_rejects_what_is_not_declared(document: Any) -> None:
    """A17: there is no way to ask for another projection or an include either."""
    with pytest.raises(ValidationError):
        NoteFilters.model_validate_json(json.dumps(document))


def test_limits_of_conditions_and_depth() -> None:
    one = {"title": {"eq": "a"}}
    where({"or": [one] * 20})
    with pytest.raises(ValidationError, match="more than 20 conditions"):
        where({"or": [one] * 21})
    where({"not": {"not": {"not": one}}})
    with pytest.raises(ValidationError, match="more than 3 nested"):
        where({"not": {"not": {"not": {"not": one}}}})
    # Far above the limit, the stack is not exhausted either.
    with pytest.raises(ValidationError):
        NoteFilters.model_validate_json('{"where":' + '{"not":' * 5000 + "{}" + "}" * 5001)

    class Flat(NoteFilters):
        max_conditions = 1
        max_depth = 0

    assert where(one, Flat) == {"t": {"$eq": "a"}}
    for bad in ({"or": [one]}, {"created_at": {"gte": "2026-01-01T00:00:00Z"}, **one}):
        with pytest.raises(ValidationError):
            where(bad, Flat)


def test_order() -> None:
    class Combined(Filters[Note]):
        sort = sort_by(Note.views.desc(), Note.title.asc(), Note.title.desc(), max_orders=2)

    query = Note.find()
    assert NoteFilters().apply(query).compile().sort == (("created_at", -1),)
    assert NoteFilters(sort=["-title"]).apply(query).compile().sort == (("t", -1),)
    pinned = NoteFilters(sort=["title"]).apply(query.sort(Note.views.desc()))
    assert pinned.compile().sort == (("views", -1), ("t", 1))
    both = Combined(sort=["title", "-views"]).apply(query)
    assert both.compile().sort == (("t", 1), ("views", -1))
    with pytest.raises(ValidationError, match="repeated"):
        Combined(sort=["title", "-title"])


def test_filters_only_narrow_the_query() -> None:
    mine = Note.find().where(Note.title.eq("mine"))
    others = NoteFilters(where={"or": [{"title": {"eq": "a"}}, {"title": {"eq": "b"}}]})
    assert others.apply(mine).compile().filter == {
        "$and": [{"t": {"$eq": "mine"}}, {"$or": [{"t": {"$eq": "a"}}, {"t": {"$eq": "b"}}]}]
    }
    # The same conditions work for other operations.
    delete = Note.delete().where(*NoteFilters(where={"title": {"eq": "a"}}).predicates())
    assert delete.compile().filter == {"t": {"$eq": "a"}}


def test_wrong_model_is_rejected() -> None:
    with pytest.raises(InvalidQueryError):
        ItemFilters(where={"code": {"eq": "a"}}).apply(Note.find())  # type: ignore[arg-type]


def test_json_schema_describes_the_format() -> None:
    schema = NoteFilters.model_json_schema()
    assert schema["properties"].keys() == {"where", "sort", "size", "after"}
    assert schema["properties"]["sort"]["items"]["enum"] == ["-created_at", "title", "-title"]
    assert schema["properties"]["size"]["maximum"] == 50
    document = schema["$defs"]["NoteFiltersWhere"]
    assert document["additionalProperties"] is False
    assert document["properties"].keys() == {
        "id", "title", "created_at", "author", "and", "or", "not",
    }  # fmt: skip
    assert document["properties"]["not"] == {"$ref": "#/$defs/NoteFiltersWhere"}
    dates = schema["$defs"]["NoteFiltersCreatedAt"]
    assert dates["properties"].keys() == {"gte", "lt"} and dates["minProperties"] == 1
    assert dates["properties"]["gte"] == {"title": "Gte", "type": "string", "format": "date-time"}
    assert document["properties"]["author"] == {
        "anyOf": [{"type": "string"}, {"$ref": "#/$defs/NoteFiltersAuthor"}]
    }
    assert document["properties"]["created_at"] == {"$ref": "#/$defs/NoteFiltersCreatedAt"}
    # Internal fields do not appear, not even under their MongoDB name.
    assert "internal_tag" not in json.dumps(schema) and "author.n" not in json.dumps(schema)


# --------------------------------------------------------------------------- declaration


def declare(value: Any, base: Any = Filters[Note], name: str = "p") -> Any:
    return type("Bad", (base,), {name: value})


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (lambda: filter_by(), "at least one"),
        (lambda: filter_by(Item.code.eq), "does not belong"),
        (lambda: filter_by(Note.internal_tag.eq), "internal"),
        (lambda: filter_by(Note.author.at(Author.email).eq), "internal"),
        (lambda: filter_by(Note.author.eq), "embedded"),
        (lambda: filter_by(Note.title.eq, max_values=3), "max_values"),
        (lambda: filter_by(Note.title.eq, Note.title.eq), "repeated"),
        (lambda: filter_by(Note.title.eq, Note.body.ne), "same field"),
        (lambda: filter_by(Note.title.eq, name="or"), "reserved"),
        (lambda: filter_by(lambda v: Note.title.eq(v)), "takes conditions"),
        (lambda: filter_by(Note.title.at), "takes conditions"),  # type: ignore[arg-type]
        (lambda: sort_by(Note.title.asc()), "must be sort"),
    ],
)
def test_invalid_filters(value: Any, message: str) -> None:
    with pytest.raises(InvalidFilterError, match=message):
        declare(value())


def test_fields_inside_a_union() -> None:
    class Card(Embedded):
        kind: Attr[Literal["card"]] = default("card")
        note: Attr[Annotated[str, Internal()]] = default("")

    class Transfer(Embedded):
        kind: Attr[Literal["transfer"]] = default("transfer")
        note: Attr[str] = default("")

    class Payment(Model):
        id: Attr[str]
        method: Attr[Annotated[Card | Transfer, Field(discriminator="kind")]]

    class PaymentFilters(Filters[Payment]):
        note = filter_by(Payment.method.at(Transfer.note).eq)

    assert where({"note": {"eq": "a"}}, PaymentFilters, Payment) == {"method.note": {"$eq": "a"}}
    with pytest.raises(InvalidFilterError, match="internal"):
        declare(filter_by(Payment.method.at(Card.note).eq), Filters[Payment])
    with pytest.raises(InvalidFilterError, match="field of the embedded model"):
        declare(filter_by(Payment.method.eq), Filters[Payment])


def test_invalid_orders_and_names() -> None:
    title = Note.title
    with pytest.raises(InvalidFilterError, match="internal"):
        declare(sort_by(Note.internal_tag.asc()), name="sort")
    with pytest.raises(InvalidFilterError, match="at least one"):
        declare(sort_by(), name="sort")
    with pytest.raises(InvalidFilterError, match="repeated"):
        declare(sort_by(title.asc(), title.asc()), name="sort")
    with pytest.raises(InvalidFilterError, match="single scalar type"):
        declare(sort_by(Note.tags.asc()), PagedFilters[Note], "sort")
    for name in ("copy", "page", "size", "where"):
        with pytest.raises(InvalidFilterError, match="reserved"):
            declare(filter_by(title.eq), PagedFilters[Note], name)
    with pytest.raises(InvalidFilterError, match="needs a model"):
        declare(filter_by(title.eq), Filters)
    with pytest.raises(InvalidFilterError, match="no annotation"):
        type("Bad", (Filters[Note],), {"__annotations__": {"p": str}, "p": filter_by(title.eq)})


def test_inheritance_and_application_parameters() -> None:
    class Narrow(NoteFilters):
        title = filter_by(Note.body.eq)
        locale: str = "es"

    filters = Narrow(where={"title": {"eq": "a"}, "author": {"eq": "b"}}, locale="en")
    assert filters.locale == "en"
    assert filters.apply(Note.find()).compile().filter == {
        "$and": [{"body": {"$eq": "a"}}, {"author.n": {"$eq": "b"}}]
    }
    assert Narrow().sort == ["-created_at"]
    assert where({"title": {"eq": "a"}}) == {"t": {"$eq": "a"}}


# --------------------------------------------------------------------------- HTTP

app = FastAPI()


@app.api_route("/notes", methods=["QUERY"], response_model=Page[NoteRow])
@app.post("/notes/search", response_model=Page[NoteRow])
async def by_body(filters: NoteFilters) -> Page[NoteRow]:
    return await filters.page(Note.find().select(NoteRow))


@app.get("/notes", response_model=Page[NoteRow])
async def by_url(filters: Annotated[NoteFilters, Query()]) -> Page[NoteRow]:
    return await filters.page(Note.find().select(NoteRow))


async def test_invalid_requests() -> None:
    bad: list[Any] = [
        {"where": {"internal_tag": {"eq": "a"}}},
        {"where": {"created_at": {"gte": "2026-01-01"}}},
        {"sort": ["body"]},
        {"size": 51},
    ]
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:
        for document in bad:
            assert (await http.request("QUERY", "/notes", json=document)).status_code == 422
            params = {k: json.dumps(v) if k == "where" else v for k, v in document.items()}
            assert (await http.get("/notes", params=params)).status_code == 422
        for text in ("{", "a", "[]", '{"title": {"eq": NaN}}'):
            assert (await http.get("/notes", params={"where": text})).status_code == 422, text


async def test_the_same_document_by_query_post_and_get(db: OdeemContext) -> None:
    async with db:
        for title in ("a", "b", "c", "d"):
            await Note.insert(NoteCreate(title=title, body=""))
            await asyncio.sleep(0.002)
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:

            async def search(document: dict[str, Any]) -> Any:
                query = await http.request("QUERY", "/notes", json=document)
                post = await http.post("/notes/search", json=document)
                params = {k: json.dumps(v) if k == "where" else v for k, v in document.items()}
                get = await http.get("/notes", params=params)
                assert query.status_code == 200, query.text
                assert query.json() == post.json() == get.json()
                return query.json()

            document: dict[str, Any] = {
                "where": {"or": [{"title": {"in": ["a", "b"]}}, {"title": {"eq": "d"}}]},
                "sort": ["-title"],
            }
            first = await search(document)
            assert [n["title"] for n in first["items"]] == ["d", "b"]
            assert first["items"][0].keys() == {"title", "created_at"}
            second = await search(document | {"after": first["next"]})
            assert [n["title"] for n in second["items"]] == ["a"] and second["next"] is None
            since = first["items"][0]["created_at"]
            recent = await search({"where": {"created_at": {"gte": since}}})
            assert [n["title"] for n in recent["items"]] == ["d"]
            others = await search({"where": {"not": {"title": {"in": ["a", "b"]}}}})
            assert [n["title"] for n in others["items"]] == ["d", "c"]
