"""Adding to and removing from a list, against a real MongoDB."""

import asyncio
import random
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Any, Literal, Self

import pytest
from bson import Decimal128, Int64, ObjectId
from odeem import (
    Attr,
    BsonName,
    Embedded,
    Kind,
    Model,
    OdeemContext,
    Ref,
    Revision,
    UpdatedAt,
    default,
    default_factory,
    transaction,
)
from odeem.errors import (
    ConflictingUpdateError,
    InvalidQueryError,
    InvalidValueError,
    PartialWriteError,
    RevisionConflictError,
)
from odeem.lists import ListRules, _keeps_length
from pydantic import AfterValidator, Field, TypeAdapter, model_validator
from pymongo.collation import Collation
from pymongo.errors import WriteError

NOW = datetime(2026, 1, 2, 3, 4, 5, 678900, tzinfo=UTC)


class Color(Enum):
    RED = "red"


class Item(Embedded):
    sku: Attr[Annotated[str, BsonName("s")]]
    n: Attr[int] = default(0)


class Card(Embedded):
    kind: Attr[Literal["card"]] = default("card")
    last4: Attr[str]


class Transfer(Embedded):
    kind: Attr[Literal["transfer"]] = default("transfer")
    iban: Attr[str]


class Box(Embedded):
    labels: Attr[Annotated[list[str], BsonName("l")]] = default_factory(list[str])


class Crate(Embedded):
    code: Attr[str]
    labels: Attr[list[str]] = default_factory(list[str])


class Tag(Model, collection="tags"):
    id: Attr[str]


type Payment = Annotated[Card | Transfer, Field(discriminator="kind")]


def _never_one(value: list[int]) -> list[int]:
    if len(value) == 1:
        raise ValueError("one item")
    return value


class Order(Model, collection="orders"):
    id: Attr[str]
    tags: Attr[Annotated[list[str], BsonName("t")]] = default_factory(list[str])
    notes: Attr[list[str] | None] = default(None)
    route: Attr[tuple[int, ...]] = default(())
    items: Attr[list[Item]] = default_factory(list[Item])
    payments: Attr[list[Payment]] = default_factory(list[Payment])
    colors: Attr[list[Color]] = default_factory(list[Color])
    refs: Attr[list[Ref[Tag]]] = default_factory(list[Ref[Tag]])
    dates: Attr[list[datetime]] = default_factory(list[datetime])
    grid: Attr[list[list[int]]] = default_factory(list[list[int]])
    mixed: Attr[list[bool | int]] = default_factory(list[bool | int])
    facts: Attr[list[dict[str, int]]] = default_factory(list[dict[str, int]])
    codes: Attr[list[Annotated[str, Field(min_length=2)]]] = default_factory(list[str])
    three: Attr[Annotated[list[int], Field(max_length=3)]] = default_factory(list[int])
    some: Attr[Annotated[list[int], Field(min_length=1)]] = default_factory(lambda: [1])  # type: ignore[arg-type]
    pair: Attr[Annotated[list[int], Field(min_length=2, max_length=3)] | None] = default(None)
    checked: Attr[Annotated[list[int], AfterValidator(_never_one)]] = default_factory(list[int])
    box: Attr[Box | None] = default(None)
    crate: Attr[Crate | None] = default(None)
    labels: Attr[set[str]] = default_factory(set[str])
    fixed: Attr[tuple[int, str]] = default((1, "a"))
    count: Attr[int] = default(0)


class Tracked(Model, collection="tracked"):
    id: Attr[str]
    tags: Attr[list[str]] = default_factory(list[str])
    revision: Attr[Annotated[int, Revision()]] = default(0)
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


def update(key: str = "a") -> Any:
    return Order.update().where(Order.id.eq(key))


async def stored(db: OdeemContext, key: str = "a", collection: str = "orders") -> Any:
    return await db.database[collection].find_one({"_id": key})


# --------------------------------------------------------------------------- compilation


def test_what_each_method_compiles_to() -> None:
    item = Item(sku="x")
    compiled = update().push(Order.tags, "$a").add_to_set(Order.items, item).compile(now=NOW)
    assert compiled.filter == {"_id": {"$eq": "a"}}
    assert compiled.update == {"$push": {"t": "$a"}, "$addToSet": {"items": {"s": "x", "n": 0}}}
    # `$pull` would read the document as a condition.
    compiled = update().pull(Order.facts, {"$gt": 0}).compile(now=NOW)
    assert compiled.update == {"$pullAll": {"facts": [{"$gt": 0}]}}


@pytest.mark.parametrize("method", ["push", "add_to_set", "pull"])
def test_only_lists_change_item_by_item(method: str) -> None:
    for field, value in (
        (Order.labels, "a"),
        (Order.fixed, 1),
        (Order.count, 1),
        (Order.id, "a"),
        (Order.box, Box()),
    ):
        with pytest.raises(InvalidQueryError, match="Order"):
            getattr(update(), method)(field, value).compile(now=NOW)
    with pytest.raises(InvalidQueryError, match="inside the items"):
        getattr(update(), method)(Order.items.at(Item.sku), "a").compile(now=NOW)


def test_the_value_is_that_of_an_item() -> None:
    for field, value in (
        (Order.tags, 98765),
        (Order.tags, ["98765"]),
        (Order.notes, None),
        (Order.items, Card(last4="98765")),
        (Order.codes, "9"),
    ):
        for method in ("push", "add_to_set"):
            with pytest.raises(InvalidValueError, match="Order") as caught:
                getattr(update(), method)(field, value).compile(now=NOW)
            assert "9" not in str(caught.value)
    # An item stored before the constraint existed can be removed.
    update().pull(Order.codes, "9").compile(now=NOW)
    with pytest.raises(InvalidValueError):
        update().pull(Order.codes, 9).compile(now=NOW)


def test_two_changes_to_a_list_conflict() -> None:
    query = update().push(Order.tags, "a")
    for other in (query.push(Order.tags, "b"), query.set(Order.tags, []), query.unset(Order.tags)):
        with pytest.raises(ConflictingUpdateError):
            other.compile(now=NOW)


def test_what_can_break_a_rule_of_the_list_says_what_to_do() -> None:
    doubtful: Iterable[tuple[str, Any]] = [
        ("push", Order.three),
        ("add_to_set", Order.three),
        ("pull", Order.some),
        ("pull", Order.pair),
    ]
    for method, field in doubtful:
        with pytest.raises(InvalidQueryError, match='limits="check"') as caught:
            getattr(update(), method)(field, 98765).compile(now=NOW)
        assert "98765" not in str(caught.value)
        checked = getattr(update(), method)(field, 1, limits="check").compile(now=NOW)
        assert "$expr" in str(checked.filter)
        ignored = getattr(update(), method)(field, 1, limits="ignore").compile(now=NOW)
        assert ignored.filter == {"_id": {"$eq": "a"}}
    for limits in (None, "check"):
        with pytest.raises(InvalidQueryError, match="every rule"):
            update().push(Order.checked, 1, limits=limits).compile(now=NOW)
    update().push(Order.checked, 1, limits="ignore").compile(now=NOW)
    with pytest.raises(InvalidQueryError, match="limits must be"):
        update().push(Order.tags, "a", limits="other").compile(now=NOW)
    # Away from the limit, or without one, there is nothing to say.
    for safe in (
        update().pull(Order.three, 1),
        update().push(Order.some, 1),
        update().push(Order.tags, "a", limits="check"),
    ):
        assert safe.compile(now=NOW).filter == {"_id": {"$eq": "a"}}


class Several(Model, collection="several"):
    id: Attr[str]
    absent: Attr[Annotated[list[int], Field(min_length=2)]] = default_factory(lambda: [1, 2])  # type: ignore[arg-type]
    present: Attr[Annotated[list[int], Field(min_length=2)]]


def test_a_missing_list_ends_with_one_item() -> None:
    query = Several.update().where(Several.id.eq("a"))
    with pytest.raises(InvalidQueryError, match="limits"):
        query.push(Several.absent, 1).compile(now=NOW)
    query.push(Several.present, 1).compile(now=NOW)


class Whole(Model, collection="whole"):
    id: Attr[str]
    tags: Attr[list[str]] = default_factory(list[str])

    @model_validator(mode="after")
    def _few(self) -> Self:
        if len(self.tags) == 1:
            raise ValueError("one tag")
        return self


def test_a_model_validator_rejects_the_update() -> None:
    query = Whole.update().where(Whole.id.eq("a")).push(Whole.tags, "a")
    with pytest.raises(InvalidQueryError, match="without_model_validators"):
        query.compile(now=NOW)
    query.without_model_validators().compile(now=NOW)


# --------------------------------------------------------------------------- what is stored


async def test_two_processes_that_add_keep_both_items(db: OdeemContext) -> None:
    async with db:
        await Order.insert(Order(id="a", tags=["t"]))
        await asyncio.gather(*(update().push(Order.tags, f"p{i}").one() for i in range(20)))
        tags = (await stored(db))["t"]
        assert tags[0] == "t" and sorted(tags[1:]) == sorted(f"p{i}" for i in range(20))


VALUES: list[tuple[Any, Any, Any]] = [
    (Order.tags, "$total", "b"),
    (Order.notes, "a", "b"),
    (Order.route, 1, 2),
    (Order.items, Item(sku="x", n=1), Item(sku="x", n=2)),
    (Order.payments, Card(last4="1"), Transfer(iban="1")),
    (Order.colors, Color.RED, None),
    (Order.refs, Ref(Tag, "a"), Ref(Tag, "b")),
    (Order.dates, NOW, datetime(2020, 1, 1, tzinfo=UTC)),
    (Order.grid, [1, 2], [1]),
    (Order.mixed, True, 1),
    (Order.facts, {"$gt": 0}, {"$gt": 1}),
    (Order.box.at(Box.labels), "a", "b"),
]


@pytest.mark.parametrize(("field", "one", "other"), VALUES, ids=lambda v: str(v)[:20])
async def test_every_kind_of_item(db: OdeemContext, field: Any, one: Any, other: Any) -> None:
    async def read() -> list[Any]:
        value: Any = await Order.find().where(Order.id.eq("a")).one()
        for name in field.path:
            value = getattr(value, name)
        return list(value)

    async with db:
        await Order.insert(Order(id="a", notes=[], box=Box()))
        await update().push(field, one).one()
        if other is not None:
            await update().push(field, other).one()
            await update().push(field, one).one()
        before = await read()
        assert len(before) == (1 if other is None else 3)
        await update().add_to_set(field, one).one()
        assert await read() == before
        contains = Order.find().where(Order.id.eq("a"))
        assert await contains.where(field.contains(one)).count() == 1
        entity = await contains.one()
        assert await entity.save() is False

        result = await update().pull(field, one).one()
        assert (result.matched, result.modified) == (1, 1)
        left = await read()
        assert len(left) == (0 if other is None else 1)
        assert [type(v) for v in left] == ([] if other is None else [type(before[1])])
        await update().add_to_set(field, one).one()
        assert len(await read()) == len(left) + 1


async def test_whole_comparison_sees_the_change(db: OdeemContext) -> None:
    async with db:
        await Order.insert(Order(id="a", tags=["a"]))
        after = await update().push(Order.tags, "b").one_and_return("after")
        assert after.tags == ["a", "b"]
        assert await Order.find().where(Order.tags.eq(["a", "b"])).count() == 1
        before = await update().pull(Order.tags, "a").one_and_return("before")
        assert before.tags == ["a", "b"]
        assert await Order.find().where(Order.tags.eq(["b"])).count() == 1


async def test_items_are_compared_as_stored(db: OdeemContext) -> None:
    raw = db.database["orders"]
    async with db:
        await Order.insert(Order(id="a"))
        # Written before `n` existed, and in another order.
        old = [{"s": "x"}, {"n": 0, "s": "x"}]
        await raw.update_one({"_id": "a"}, {"$set": {"items": old}})
        await update().pull(Order.items, Item(sku="x")).one()
        assert (await stored(db))["items"] == old
        await update().add_to_set(Order.items, Item(sku="x")).one()
        assert (await stored(db))["items"] == [*old, {"s": "x", "n": 0}]


async def test_missing_null_and_other_values(db: OdeemContext) -> None:
    raw = db.database["orders"]
    async with db:
        for method in ("push", "add_to_set", "pull"):
            await raw.delete_many({})
            await raw.insert_many([{"_id": "a"}, {"_id": "b", "notes": None, "three": "x"}])
            change = getattr(update(), method)(Order.notes, "x")
            assert (await change.one()).matched == 1
            assert (await stored(db)).get("notes") == (None if method == "pull" else ["x"])
            with pytest.raises(WriteError):
                await getattr(update("b"), method)(Order.notes, "x").one()
            with pytest.raises(WriteError):
                await getattr(update("b"), method)(Order.three, 1, limits="ignore").one()
        # The way to start from `null`.
        start = update("b").where(Order.notes.eq(None)).set(Order.notes, [])
        assert (await start.one()).matched == 1
        await update("b").push(Order.notes, "x").one()
        assert (await stored(db, "b"))["notes"] == ["x"]


async def test_inside_an_embedded_model_that_may_be_missing(db: OdeemContext) -> None:
    async with db:
        await db.database["orders"].insert_one({"_id": "a"})
        inside = Order.crate.at(Crate.labels)
        assert (await update().push(inside, "x").one()).matched == 0
        assert (await update().pull(inside, "x").one()).matched == 1
        assert await stored(db) == {"_id": "a"}
        # Every other field of `Box` has a default.
        assert (await update().push(Order.box.at(Box.labels), "x").one()).matched == 1
        assert await stored(db) == {"_id": "a", "box": {"l": ["x"]}}


async def test_revision_and_dates_change_too(db: OdeemContext) -> None:
    async with db:
        old = datetime(2020, 1, 1, tzinfo=UTC)
        await Tracked.insert(Tracked(id="a", tags=["a"], revision=1, updated_at=old))
        stale = await Tracked.find().where(Tracked.id.eq("a")).one()
        query = Tracked.update().where(Tracked.id.eq("a"))
        result = await query.add_to_set(Tracked.tags, "a").one()
        assert result.modified == 1
        document = await stored(db, collection="tracked")
        assert document["revision"] == 2 and document["updated_at"].year > 2020
        absent = query.where(~Tracked.tags.contains("a")).push(Tracked.tags, "a")
        assert (await absent.one()).matched == 0
        stale.tags = [*stale.tags, "b"]
        with pytest.raises(RevisionConflictError):
            await stale.save()


async def test_many_and_transactions(db: OdeemContext) -> None:
    async with db:
        await Order.insert_many([Order(id="a", three=[1, 2, 3]), Order(id="b", three=[1])])
        everyone = Order.update().where(Order.count.eq(0))
        assert (await everyone.push(Order.three, 9, limits="check").many()).matched == 1
        with pytest.raises(RuntimeError):
            async with transaction():
                await everyone.push(Order.tags, "x").many()
                raise RuntimeError
        assert (await stored(db, "a"))["t"] == []
        async with transaction():
            await everyone.push(Order.tags, "x").pull(Order.three, 1).many()
        assert (await stored(db, "a"))["three"] == [2, 3]
        assert (await stored(db, "b")) | {"t": ["x"], "three": [9]} == await stored(db, "b")


class Event(Model, collection="events"):
    id: Attr[str]
    kind: Attr[Annotated[str, Kind()]]
    tags: Attr[list[str]] = default_factory(list[str])


class Click(Event, kind="click"):
    pass


async def test_from_a_base_model(db: OdeemContext) -> None:
    async with db:
        await Click.insert(Click(id="a"))
        await Event.update().where(Event.id.eq("a")).push(Event.tags, "x").one()
        await Click.update().where(Click.id.eq("a")).push(Click.tags, "y").one()
        assert (await stored(db, collection="events"))["tags"] == ["x", "y"]


# --------------------------------------------------------------------------- limits


async def test_limits_check_at_the_limit(db: OdeemContext) -> None:
    async with db:
        await Order.insert(Order(id="a", three=[1, 1], some=[1, 2, 2], pair=[1, 2]))

        async def matched(query: Any) -> int:
            return int((await query.one()).matched)

        assert await matched(update().push(Order.three, 3, limits="check")) == 1
        assert await matched(update().push(Order.three, 4, limits="check")) == 0
        assert await matched(update().add_to_set(Order.three, 4, limits="check")) == 0
        # Already there: the list does not grow.
        assert await matched(update().add_to_set(Order.three, 3, limits="check")) == 1
        assert (await stored(db))["three"] == [1, 1, 3]

        assert await matched(update().pull(Order.some, 2, limits="check")) == 1
        assert await matched(update().pull(Order.some, 1, limits="check")) == 0
        assert await matched(update().pull(Order.some, 5, limits="check")) == 1
        assert (await stored(db))["some"] == [1]

        raw = db.database["orders"]
        await raw.update_one({"_id": "a"}, {"$unset": {"pair": "", "three": ""}})
        assert await matched(update().push(Order.pair, 1, limits="check")) == 0
        assert await matched(update().pull(Order.pair, 1, limits="check")) == 1
        assert await matched(update().push(Order.three, 1, limits="check")) == 1
        for value in (None, "abc", 5, {"0": 1}):
            await raw.update_one({"_id": "a"}, {"$set": {"pair": value}})
            for method in ("push", "add_to_set", "pull"):
                query = getattr(update(), method)(Order.pair, 1, limits="check")
                assert await matched(query) == 0
            assert (await stored(db))["pair"] == value


async def test_concurrent_changes_stop_at_the_limit(db: OdeemContext) -> None:
    async with db:
        await Order.insert(Order(id="a"))
        changes = [update().push(Order.three, i, limits="check").one() for i in range(50)]
        assert sum(r.matched for r in await asyncio.gather(*changes)) == 3
        assert len((await stored(db))["three"]) == 3


NAN = float("nan")
STORED: list[Any] = [
    *(None, True, False, 0, 1, Int64(1), 1.0, -0.0, NAN, Decimal128("NaN"), Decimal128("1.00")),
    *(float("inf"), 2**53, 2.0**53, 2**53 + 1, "", "a", "A", "á", "1", "$a", "$$ROOT", b"a"),
    *(NOW, ObjectId("0" * 24), [], [1], [1.0], [[1]], ["a"], ["A"], {}, {"a": 1}, {"a": 1.0}),
    *({"a": 1, "b": 2}, {"b": 2, "a": 1}, {"$gt": 0}, {"a": {"$gt": 0}}, {"a": None}, [None]),
]


@pytest.mark.parametrize("strength", [None, 1, 2])
async def test_the_condition_predicts_the_length(db: OdeemContext, strength: int | None) -> None:
    """Every pair of values, compared with what each operator leaves, also with a collation."""
    collation = Collation("en", strength=strength) if strength else None
    documents = await db.database.create_collection("lengths", collation=collation)
    source = random.Random(1)
    lists = [[value] for value in STORED]
    lists += [source.choices(STORED, k=5) for _ in range(20)]
    await documents.insert_many([{"_id": i, "l": value} for i, value in enumerate(lists)])
    original = await documents.find().to_list()
    item: TypeAdapter[Any] = TypeAdapter(Any)
    for value in STORED:
        for op in ("$push", "$addToSet", "$pullAll"):
            predicted: dict[int, int] = {}
            for size in range(7):
                rules = ListRules(list, item, item, size, size, False)
                condition = {"$expr": _keeps_length("$l", rules, op, value)}  # type: ignore[arg-type]
                async for found in documents.find(condition, {"_id": 1}):
                    assert found["_id"] not in predicted
                    predicted[found["_id"]] = size
            await documents.update_many({}, {op: {"l": [value] if op == "$pullAll" else value}})
            lengths = {d["_id"]: len(d["l"]) async for d in documents.find()}
            assert predicted == lengths, (op, value)
            await documents.delete_many({})
            await documents.insert_many(original)


# --------------------------------------------------------------------------- pull_where()


def test_what_pull_where_compiles_to() -> None:
    compiled = update().pull_where(Order.items, Item.sku.eq("$x"), Item.n.gt(1)).compile(now=NOW)
    conditions = [{"s": {"$eq": "$x"}}, {"n": {"$gt": 1}}]
    assert compiled.update == {"$pull": {"items": {"$and": conditions}}}
    assert compiled.filter == {"_id": {"$eq": "a"}}


def test_what_pull_where_rejects() -> None:
    for build, message in (
        (lambda: update().pull_where(Order.items), "at least one|missing"),
        (lambda: update().pull_where(Order.items, Card.last4.eq("1")), "does not contain"),
        (lambda: update().pull_where(Order.tags, Item.sku.eq("1")), "does not contain"),
        (lambda: update().pull_where(Order.box, Box.labels.contains("a")), "only a list"),
        (
            lambda: update().pull_where(Order.payments, Card.last4.eq("1"), Transfer.iban.eq("1")),
            "at once",
        ),
        (
            lambda: update().pull_where(Order.items, Item.n.eq(1)).push(Order.items, Item(sku="x")),
            "overlap",
        ),
        (
            lambda: update().pull_where(Order.items, Item.n.eq(1)).or_insert(Order(id="a")),
            "cannot remove",
        ),
    ):
        with pytest.raises((InvalidQueryError, ConflictingUpdateError, TypeError), match=message):
            build().compile(now=NOW)


class Team(Model, collection="teams"):
    id: Attr[str]
    members: Attr[Annotated[list[Item], Field(min_length=1)]]


def test_pull_where_does_not_count_what_is_left() -> None:
    query = Team.update().where(Team.id.eq("a"))
    for limits in (None, "check"):
        with pytest.raises(InvalidQueryError, match='limits="ignore"'):
            query.pull_where(Team.members, Item.n.eq(1), limits=limits).compile(now=NOW)  # type: ignore[arg-type]
    query.pull_where(Team.members, Item.n.eq(1), limits="ignore").compile(now=NOW)


async def test_pull_where_removes_every_item_that_meets_all(db: OdeemContext) -> None:
    card, other, transfer = Card(last4="1"), Card(last4="2"), Transfer(iban="1")
    async with db:
        items = [Item(sku="x", n=1), Item(sku="x", n=2), Item(sku="y", n=2), Item(sku="x", n=2)]
        await Order.insert(Order(id="a", items=items, payments=[card, transfer, other]))
        await Order.insert(Order(id="b"))
        query = Order.update().where(Order.count.eq(0))
        # Not the items that meet only one of the conditions.
        result = await query.pull_where(Order.items, Item.sku.eq("x"), Item.n.eq(2)).many()
        assert (result.matched, result.modified) == (2, 1)
        found = await Order.find().where(Order.id.eq("a")).one()
        assert found.items == [items[0], items[2]]
        # A transfer has no `last4`, and it is not a card either.
        await query.pull_where(Order.payments, Card.last4.ne("1")).many()
        after = await update().pull_where(Order.items, ~Item.n.eq(1)).one_and_return("after")
        assert after.payments == [card, transfer] and after.items == [items[0]]
        await update().pull_where(Order.items, Item.sku.eq("x") | Item.sku.eq("y")).one()
        assert (await stored(db))["items"] == []


async def test_pull_where_removes_what_matches_finds(db: OdeemContext) -> None:
    """The same conditions, on every shape that a list can have stored."""
    shapes: list[Any] = [
        *({"s": "x", "n": 1}, {"s": "x"}, {"n": 0, "s": "x"}, {"s": "y", "n": None}, {}),
        *(None, 5, "x", [], ["x"], [{"s": "x", "n": 1}]),
    ]
    conditions: list[Any] = [
        *(Item.sku.eq("x"), ~Item.sku.eq("x"), Item.n.ne(1), Item.n.gt(0)),
        *(~(Item.sku.eq("x") & Item.n.eq(1)), Item.sku.in_(["x", "y"])),
    ]
    raw = db.database["orders"]
    async with db:
        for condition in conditions:
            await raw.delete_many({})
            await raw.insert_many([{"_id": str(i), "items": [s]} for i, s in enumerate(shapes)])
            matching = {"items": Order.find().where(Order.items.matches(condition))}
            wanted = {d["_id"] async for d in raw.find(matching["items"].compile().filter)}
            everyone = Order.update().where(~Order.id.eq(""))
            await everyone.pull_where(Order.items, condition).many()
            assert {d["_id"] async for d in raw.find({"items": {"$size": 0}})} == wanted


# --------------------------------------------------------------------------- upserts


async def test_an_upsert_adds_to_an_empty_list(db: OdeemContext) -> None:
    async with db:
        for expected in (["x"], ["x", "x"]):
            upsert = update().push(Order.tags, "x").add_to_set(Order.items, Item(sku="x"))
            upsert = upsert.inc(Order.count, 1).set(Order.route, (1,)).unset(Order.notes)
            entity = await upsert.or_insert(Order(id="a")).one_and_return("after")
            assert entity.tags == expected and entity.items == [Item(sku="x")]
        assert entity.count == 2 and entity.route == (1,)
        assert "notes" not in await stored(db)
        inside = Order.update().where(Order.id.eq("b")).push(Order.tags, "y")
        assert (await inside.or_insert(Order(id="b", box=Box(labels=["z"]))).one()).inserted
        assert (await stored(db, "b"))["box"] == {"l": ["z"]}


async def test_an_upsert_that_cannot_be_exact_sends_nothing(db: OdeemContext) -> None:
    push = update().push(Order.tags, "x")
    rejected: list[tuple[Any, str]] = [
        (push.or_insert(Order(id="a", tags=["x"])), "is empty"),
        (update().push(Order.notes, "x").or_insert(Order(id="a")), "is empty"),
        (update().pull(Order.tags, "x").or_insert(Order(id="a")), "cannot remove"),
        (push.inc(Order.count, 1).or_insert(Order(id="a", count=5)), "does not start from 0"),
        (
            update().push(Order.three, 1, limits="check").or_insert(Order(id="a")),
            'limits="check"',
        ),
        (update().push(Order.crate.at(Crate.labels), "x").or_insert(Order(id="a")), "crate"),
    ]
    good = Order.update().where(Order.id.eq("b")).push(Order.tags, "x").or_insert(Order(id="b"))
    async with db:
        for upsert, message in rejected:
            with pytest.raises(InvalidQueryError, match=message):
                await upsert.one()
            with pytest.raises(InvalidQueryError, match=message):
                await Order.upsert_many([good, upsert])
        # Even so, a new document is always valid.
        one = update().push(Order.checked, 1, limits="ignore").or_insert(Order(id="a"))
        with pytest.raises(InvalidValueError, match="checked"):
            await one.one()
        assert await stored(db, "a") is None and await stored(db, "b") is None


async def test_an_upsert_validates_the_new_document(db: OdeemContext) -> None:
    query = Whole.update().where(Whole.id.eq("a")).push(Whole.tags, "a")
    async with db:
        with pytest.raises(InvalidValueError, match="Whole"):
            await query.without_model_validators().or_insert(Whole(id="a")).one()
        with pytest.raises(PartialWriteError):
            await db.database["orders"].insert_one({"_id": "a", "t": None})
            good = Order.update().where(Order.id.eq("b")).push(Order.tags, "x")
            await Order.upsert_many(
                [
                    update().push(Order.tags, "x").or_insert(Order(id="a")),
                    good.or_insert(Order(id="b")),
                ]
            )
        assert (await stored(db, "b"))["t"] == ["x"]
