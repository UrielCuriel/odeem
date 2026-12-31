"""Complete walkthrough on a real MongoDB: codec, reading and writing."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, cast
from uuid import UUID, uuid4

import pytest
from bson import Decimal128, ObjectId
from models import Author, Note, NoteCreate, NotePatch, NoteSummary, Tag
from odeem import Attr, BsonName, Contract, Embedded, Model, OdeemContext, default
from odeem.errors import (
    InvalidQueryError,
    InvalidValueError,
    MultipleResultsError,
    NotFoundError,
)
from odeem.fields import Expr
from pydantic import ValidationError


class Color(Enum):
    RED = "red"


class Line(Embedded):
    price: Attr[Annotated[Decimal, BsonName("p")]]


class Order(Model, collection="orders"):
    id: Attr[UUID]
    color: Attr[Color]
    lines: Attr[list[Line]]
    by_sku: Attr[dict[str, Line]]
    when: Attr[datetime]


async def test_note_lifecycle(db: OdeemContext) -> None:
    async with db:
        note = await Note.insert(NoteCreate(title="Hola", body="b"), internal_tag="x")
        assert note.internal_tag == "x" and note.created_at == note.updated_at
        assert await Note.find().where(Note.id.eq(note.id)).one() == note

        await asyncio.sleep(0.002)
        update = Note.update().where(Note.id.eq(note.id))
        result = await update.apply(NotePatch(title="Café")).set(Note.body, "c").one()
        assert (result.matched, result.modified) == (1, 1)

        await update.set(Note.author, Author(name="Ada", email="a@example.org")).one()
        stored = await db.database["notes"].find_one({})
        assert stored is not None
        assert stored["t"] == "Café" and stored["body"] == "c"
        assert stored["author"] == {"n": "Ada", "email": "a@example.org"}
        assert stored["updated_at"] > stored["created_at"]

        by_author = Note.find().where(Note.author.at(Author.name).eq("Ada"))
        summary = await by_author.select(NoteSummary).one()
        assert summary.model_dump(exclude={"id", "created_at"}) == {
            "title": "Café",
            "author": {"name": "Ada"},
        }


class City(Embedded):
    name: Attr[str]


class Address(Embedded):
    street: Attr[str]
    city: Attr[City | None]


class Person(Model, collection="people"):
    id: Attr[str]
    home: Attr[Address | None]
    others: Attr[list[Address] | None]


class CityName(Contract[City]):
    name: str


class AddressCity(Contract[Address]):
    city: CityName | None


class PersonCities(Contract[Person]):
    home: AddressCity | None
    others: list[AddressCity] | None


async def test_projecting_inside_a_null_embedded_model(db: OdeemContext) -> None:
    """MongoDB leaves out `home` if it is null and `home.city.name` is projected."""
    empty = Address(street="s", city=None)
    full = Address(street="s", city=City(name="x"))
    async with db:
        await Person.insert(Person(id="a", home=None, others=None))
        await Person.insert(Person(id="b", home=empty, others=[empty, full]))
        rows = await Person.find().sort(Person.id.asc()).select(PersonCities).to_list()
        assert [r.model_dump() for r in rows] == [
            {"home": None, "others": None},
            {"home": {"city": None}, "others": [{"city": None}, {"city": {"name": "x"}}]},
        ]


async def test_unknown_stored_fields_survive_updates(db: OdeemContext) -> None:
    async with db:
        note = await Note.insert(NoteCreate(title="a", body="b"))
        await db.database["notes"].update_one({}, {"$set": {"legacy": 1}})
        assert (await Note.find().one()).id == note.id
        await Note.update().where(Note.id.eq(note.id)).set(Note.body, "c").one()
        stored = await db.database["notes"].find_one({})
        assert stored is not None and stored["legacy"] == 1


async def test_cardinality_and_count(db: OdeemContext) -> None:
    async with db:
        with pytest.raises(NotFoundError):
            await Note.find().one()
        assert await Note.find().one_or_none() is None
        for title in ("a", "b", "c"):
            await Note.insert(NoteCreate(title=title, body=""))
        with pytest.raises(MultipleResultsError):
            await Note.find().one_or_none()
        page = Note.find().where(Note.title.in_(["a", "c"])).sort(Note.title.desc())
        assert [n.title for n in await page.to_list()] == ["c", "a"]
        assert await page.count() == 2
        second = page.skip(1).limit(1)
        assert [n.title for n in await second.to_list()] == ["a"]
        assert await second.count() == 2


async def test_codec_round_trip(db: OdeemContext) -> None:
    line = Line(price=Decimal("1.10"))
    order = Order(
        id=uuid4(),
        color=Color.RED,
        lines=[line],
        by_sku={"x": line},
        when=datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=UTC),
    )
    async with db:
        saved = await Order.insert(order)
        assert saved.when.microsecond == 123000
        found = await Order.find().where(Order.id.eq(order.id), Order.color.eq(Color.RED)).one()
        assert found == saved
        raw = await db.database["orders"].find_one({})
        assert raw is not None
        assert raw["lines"] == [{"p": Decimal128("1.10")}] and raw["color"] == "red"


async def test_atomic_claim_under_concurrency(db: OdeemContext) -> None:
    async with db:
        note = await Note.insert(NoteCreate(title="job", body=""))
        claim = Note.update().where(Note.id.eq(note.id), Note.views.eq(0)).inc(Note.views, 1)
        claims = await asyncio.gather(*(claim.one_and_return("after") for _ in range(10)))
        winners = [c for c in claims if c]
        assert len(winners) == 1 and winners[0].views == 1
        before = (
            await Note.update()
            .where(Note.id.eq(note.id))
            .inc(Note.views, 1)
            .one_and_return("before")
        )
        assert before is not None and before.views == 1
        missing = Note.update().where(Note.id.eq(ObjectId())).set(Note.body, "x")
        assert await missing.one_and_return("after") is None


async def test_no_indexes_are_created_implicitly(db: OdeemContext) -> None:
    async with db:
        await Note.insert(NoteCreate(title="a", body=""))
        assert list(await db.database["notes"].index_information()) == ["_id_"]


async def test_delete_and_explain(db: OdeemContext) -> None:
    async with db:
        for key in "abc":
            await Tag.insert(Tag(id=key, label="x"))
        plan = await Tag.find().where(Tag.id.eq("a")).sort(Tag.label.asc()).explain()
        assert plan["queryPlanner"]["parsedQuery"] == {"_id": {"$eq": "a"}}
        by_label = Tag.delete().where(Tag.label.eq("x"))
        assert await by_label.one() == 1
        assert await by_label.many() == 2
        assert await by_label.many() == 0


async def test_mutated_entity_is_validated_before_writing(db: OdeemContext) -> None:
    tag = Tag(id="a", label="b")
    tag.label = 5  # type: ignore[assignment]
    async with db:
        with pytest.raises(ValidationError):
            await Tag.insert(tag)
        assert await Tag.find().count() == 0


async def test_contains_in_every_type_stored_as_an_array(db: OdeemContext) -> None:
    class Team(Model, collection="teams"):
        id: Attr[str]
        members: Attr[set[str]]
        owners: Attr[frozenset[int] | None] = default(None)
        path: Attr[tuple[str, ...]] = default(())

    async with db:
        await Team.insert(
            Team(id="a", members={"ada", "bob"}, owners=frozenset({1}), path=("x", "y"))
        )
        await Team.insert(Team(id="b", members={"bob"}))

        async def found(condition: Expr[Team]) -> list[str]:
            return [t.id for t in await Team.find().where(condition).sort(Team.id.asc()).to_list()]

        assert await found(Team.members.contains("ada")) == ["a"]
        assert await found(Team.members.contains("bob")) == ["a", "b"]
        assert await found(~Team.members.contains("ada")) == ["b"]
        assert await found(Team.path.contains("y")) == ["a"]
        owners: Any = Team.owners
        assert await found(owners.contains(1)) == ["a"]
        with pytest.raises(InvalidValueError, match="members"):
            Team.find().where(Team.members.contains(cast("Any", 1))).compile()


def test_contains_needs_items_of_one_type() -> None:
    class Point(Model, collection="points"):
        id: Attr[str]
        at: Attr[tuple[str, int]]
        by_name: Attr[dict[str, int]]

    for ref in (Point.id, Point.at, Point.by_name):
        with pytest.raises(InvalidQueryError, match="is not a list, a set or a tuple"):
            Point.find().where(cast("Any", ref).contains("a")).compile()
