"""Conditions on one embedded value (docs/design-docs/conditions-on-one-item.md)."""

import random
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import pytest
from bson import Decimal128, Int64
from odeem import (
    Attr,
    BsonName,
    Embedded,
    Index,
    Kind,
    Model,
    OdeemContext,
    declared_indexes,
    default,
    default_factory,
)
from odeem.context import current_scope
from odeem.errors import InvalidIndexError, InvalidQueryError, InvalidValueError
from odeem.fields import Expr
from odeem.meta import exactly
from pydantic import Field

ARRAY = {"$type": "array"}


class Holder(Embedded):
    name: Attr[Annotated[str, BsonName("n")]]
    age: Attr[int] = default(0)


class Item(Embedded):
    sku: Attr[Annotated[str, BsonName("s")]]
    units: Attr[int] = default(0)
    note: Attr[str | None] = default(None)
    holder: Attr[Holder | None] = default(None)
    marks: Attr[list[Holder]] = default_factory(list[Holder])


class Priced(Embedded):
    amount: Attr[int]


class Card(Priced):
    kind: Attr[Annotated[Literal["card"], BsonName("k")]] = default("card")
    size: Attr[int] = default(0)
    items: Attr[list[Item]] = default_factory(list[Item])
    holder: Attr[Holder | None] = default(None)


class Transfer(Priced):
    kind: Attr[Annotated[Literal["transfer"], BsonName("k")]] = default("transfer")
    size: Attr[str] = default("")


class Cash(Embedded):
    kind: Attr[Annotated[Literal["cash", "coins"], BsonName("k")]]
    amount: Attr[Annotated[int, BsonName("a")]]


type Method = Annotated[Card | Transfer | Cash, Field(discriminator="kind")]


class One(Embedded):
    v: Attr[Literal[1]] = default(1)
    amount: Attr[int] = default(0)


class Two(Embedded):
    v: Attr[Literal[2]] = default(2)
    amount: Attr[int] = default(0)


type Numbered = Annotated[One | Two, Field(discriminator="v")]


class Order(Model, collection="orders"):
    id: Attr[int]
    payment: Attr[Annotated[Method | None, BsonName("p")]] = default(None)
    tries: Attr[Annotated[list[Method], BsonName("t")]] = default_factory(list[Method])
    item: Attr[Item | None] = default(None)
    items: Attr[Annotated[list[Item], BsonName("i")]] = default_factory(list[Item])
    numbered: Attr[Numbered | None] = default(None)
    numbers: Attr[list[Numbered]] = default_factory(list[Numbered])


FIVE = Card.amount.eq(5)
ITEM = Item.units.eq(5)


def compiled(*exprs: Expr[Order]) -> Any:
    return Order.find().where(*exprs).compile().filter


async def ids(*exprs: Expr[Order]) -> list[Any]:
    """Without loading them, because some of the documents cannot be read."""
    collection = current_scope().collection("orders")
    found = await collection.find(compiled(*exprs), {"_id": 1}).sort("_id").to_list()
    return [document["_id"] for document in found]


# --------------------------------------------------------------- compilation


def test_what_each_form_compiles_to() -> None:
    kind = {"k": exactly({"$eq": "card"})}
    five = {"amount": {"$eq": 5}}
    assert compiled(Order.tries.matches(FIVE)) == {"t": {"$elemMatch": {"$and": [kind, five]}}}
    assert compiled(Order.items.matches(ITEM)) == {
        "i": {
            "$elemMatch": {"$and": [{"units": {"$eq": 5}}]},
            "$not": {"$elemMatch": ARRAY},
        }
    }
    assert compiled(Order.payment.matches(FIVE)) == {
        "$and": [
            {"p": {"$not": ARRAY}},
            {"p.k": exactly({"$eq": "card"})},
            {"p.amount": {"$eq": 5}},
        ]
    }
    assert compiled(Order.item.matches(ITEM)) == {
        "$and": [{"item": {"$type": "object", "$not": ARRAY}}, {"item.units": {"$eq": 5}}]
    }


def test_names_operators_and_nested_values_are_relative_to_the_value() -> None:
    inner = Item.holder.matches(~Holder.name.eq("$gt") | Holder.age.gt(1))
    assert compiled(Order.payment.matches(Card.items.matches(inner)))["$and"][2] == {
        "p.items": {
            "$elemMatch": {
                "$and": [
                    {
                        "$and": [
                            {"holder": {"$type": "object", "$not": ARRAY}},
                            {
                                "$or": [
                                    {"$nor": [{"holder.n": {"$eq": "$gt"}}]},
                                    {"holder.age": {"$gt": 1}},
                                ]
                            },
                        ]
                    }
                ]
            },
            "$not": {"$elemMatch": ARRAY},
        }
    }


def test_conditions_about_what_several_variants_share() -> None:
    found = compiled(Order.tries.matches(Priced.amount.eq(5)))
    assert found["t"]["$elemMatch"]["$and"][0] == {"k": exactly({"$in": ["card", "transfer"]})}
    # With another one about a card, only a card meets both.
    found = compiled(Order.tries.matches(Priced.amount.eq(5), Card.size.eq(1)))
    assert found["t"]["$elemMatch"]["$and"][0] == {"k": exactly({"$eq": "card"})}


class Base(Embedded):
    total: Attr[int]


class Renamed(Base):
    kind: Attr[Literal["r"]] = default("r")
    total: Attr[Annotated[int, BsonName("tt")]]


class Kept(Base):
    kind: Attr[Literal["k"]] = default("k")


class Bill(Model, collection="bills"):
    id: Attr[int]
    either: Attr[Annotated[Renamed | Kept, Field(discriminator="kind")]]
    renamed: Attr[Renamed]
    mixed: Attr[Item | list[Item]]
    deep: Attr[list[list[Item]]] = default_factory(list[list[Item]])
    named: Attr[dict[str, Item]] = default_factory(dict[str, Item])
    number: Attr[int] = default(0)


def test_a_condition_uses_the_names_of_the_stored_model() -> None:
    query = Bill.find().where(Bill.renamed.matches(Base.total.eq(1)))
    assert query.compile().filter["$and"][1] == {"renamed.tt": {"$eq": 1}}
    with pytest.raises(InvalidQueryError, match=r"Bill\.either: .* same in Renamed and Kept"):
        Bill.find().where(Bill.either.matches(Base.total.eq(1))).compile()


def test_what_matches_rejects() -> None:
    order: Any = Order
    bill: Any = Bill
    for build, message in (
        (lambda: order.payment.matches(), "at least one condition"),
        (lambda: order.payment.matches({"k": "card"}), "only accepts"),
        (lambda: order.payment.matches(FIVE | True), "only accepts"),
        (lambda: order.payment.matches(FIVE, Transfer.size.eq("")), "Card and Transfer at once"),
        (lambda: order.payment.matches(FIVE | Transfer.size.eq("")), "Card and Transfer at once"),
        (lambda: order.payment.matches(ITEM), "does not contain Item"),
        (lambda: bill.number.matches(ITEM), "does not contain Item"),
        (lambda: bill.mixed.matches(ITEM), "one embedded model or a list"),
        (lambda: bill.deep.matches(ITEM), "a dict or a list of lists"),
        (lambda: bill.named.matches(ITEM), "a dict or a list of lists"),
    ):
        with pytest.raises(InvalidQueryError, match=message):
            build()
    with pytest.raises(InvalidValueError) as error:
        compiled(order.payment.matches(Card.amount.eq({"$gt": "secret"})))  # type: ignore[arg-type]
    assert "Card.amount" in str(error.value) and "secret" not in str(error.value)
    with pytest.raises(InvalidQueryError, match="does not belong to Order"):
        order.find().where(Bill.renamed.matches(Base.total.eq(1)))


def test_matches_is_not_for_partial_indexes_nor_upserts() -> None:
    class Partial(Model):
        id: Attr[int]
        item: Attr[Item]

        @classmethod
        def indexes(cls) -> list[Index]:
            return [Index(cls.id.asc(), where=cls.item.matches(ITEM))]

    with pytest.raises(InvalidIndexError, match=r"Partial: .* matches\(\)"):
        declared_indexes(Partial)
    update = Order.update().where(Order.id.eq(1), Order.item.matches(ITEM))
    with pytest.raises(InvalidQueryError, match=r"only accepts eq\(\)"):
        update.or_insert(Order(id=1)).compile(now=datetime(2026, 1, 2, tzinfo=UTC))


# --------------------------------------------------------------- against MongoDB


async def store(db: OdeemContext, name: str, *values: Any) -> None:
    """One document for each value, from 0. `...` leaves the field out."""
    await db.database["orders"].delete_many({})
    await db.database["orders"].insert_many(
        [{"_id": i} | ({} if value is ... else {name: value}) for i, value in enumerate(values)]
    )


async def test_the_same_item_meets_every_condition(db: OdeemContext) -> None:
    async with db:
        await Order.insert_many(
            [
                Order(id=1, tries=[Card(amount=1, size=9), Card(amount=9, size=1)]),
                Order(id=2, tries=[Card(amount=1, size=1), Transfer(amount=9)]),
                Order(id=3, tries=[Card(amount=9, size=9)]),
            ]
        )
        one = Card.amount.gt(5), Card.size.gt(5)
        amount, size = Order.tries.at(Card.amount), Order.tries.at(Card.size)
        assert await ids(amount.gt(5), size.gt(5)) == [1, 3]
        assert await ids(Order.tries.matches(*one)) == [3]
        assert await ids(Order.tries.matches(one[0] & one[1])) == [3]
        assert await ids(Order.tries.matches(one[0] | one[1])) == [1, 3]
        assert await ids(Order.tries.matches(~one[0], ~one[1])) == [2]
        assert await ids(~Order.tries.matches(*one)) == [1, 2]
        either = Order.tries.matches(*one) | Order.tries.matches(Transfer.amount.eq(9))
        assert await ids(either) == [2, 3]
        assert [o.id for o in await Order.find().where(either).to_list()] == [2, 3]
        # It also decides what is written.
        assert (await Order.delete().where(Order.tries.matches(*one)).many()) == 1


async def test_the_same_path_with_another_type(db: OdeemContext) -> None:
    async with db:
        await store(
            db, "p", {"k": "card", "size": 5}, {"k": "transfer", "size": "5"}, {"k": "card"}
        )
        assert await ids(Order.payment.matches(Card.size.eq(5))) == [0]
        assert await ids(Order.payment.matches(Card.size.ne(5))) == [2]
        assert await ids(Order.payment.matches(Card.size.lt(9))) == [0]
        assert await ids(Order.payment.matches(Transfer.size.eq("5"))) == [1]
        assert await ids(Order.payment.matches(Transfer.size.ne("5"))) == []
        assert await ids(Order.payment.matches(Transfer.size.lt("9"))) == [1]


CARD5, CARD0 = {"k": "card", "amount": 5}, {"k": "card", "amount": 0}
ITEM5, ITEM0 = {"s": "a", "units": 5}, {"s": "a", "units": 0}
type Row = tuple[Any, bool, bool]
"""What is stored, and whether `matches(c)` and `matches(~c)` find it."""

SHARED: list[Row] = [
    (None, False, False),
    (..., False, False),
    ("card", False, False),
    (5, False, False),
    ([], False, False),
]
KINDS: list[Row] = [
    ({"k": "transfer", "amount": 5}, False, False),
    ({"k": ["card"], "amount": 5}, False, False),
    ({"k": ["card", "transfer"], "amount": 0}, False, False),
    ({"k": None, "amount": 5}, False, False),
    ({"amount": 5}, False, False),
]


@pytest.mark.parametrize(
    ("name", "field", "condition", "rows"),
    [
        pytest.param(
            "p",
            Order.payment,
            FIVE,
            [
                *SHARED,
                *KINDS,
                (CARD5, True, False),
                (CARD0, False, True),
                ({"k": "card"}, False, True),
            ]
            + [([CARD5], False, False), ([CARD5, CARD0], False, False)],
            id="single union",
        ),
        pytest.param(
            "item",
            Order.item,
            ITEM,
            [*SHARED, (ITEM5, True, False), (ITEM0, False, True), ({}, False, True)]
            + [([ITEM5], False, False), ([ITEM0], False, False), ([[ITEM0]], False, False)],
            id="single model",
        ),
        pytest.param(
            "t",
            Order.tries,
            FIVE,
            [
                *SHARED,
                (CARD5, False, False),
                (CARD0, False, False),
                ([None, 5, "card"], False, False),
            ]
            + [([value], five, other) for value, five, other in KINDS]
            + [([CARD5], True, False), ([CARD0], False, True), ([CARD5, CARD0], True, True)]
            + [([[CARD5]], False, False), ([[CARD0]], False, False)]
            + [([None, CARD5], True, False), ([[CARD0], CARD5], True, False)],
            id="list of a union",
        ),
        pytest.param(
            "i",
            Order.items,
            ITEM,
            [*SHARED, (ITEM5, False, False), (ITEM0, False, False), ([None, 5, "a"], False, False)]
            + [([ITEM5], True, False), ([ITEM0], False, True), ([ITEM5, ITEM0], True, True)]
            + [([[ITEM5]], False, False), ([[ITEM0]], False, False)]
            + [([None, ITEM5], True, False), ([[ITEM0], ITEM5], False, False)],
            id="list of one model",
        ),
    ],
)
async def test_what_it_matches_exactly(
    db: OdeemContext, name: str, field: Any, condition: Any, rows: list[Row]
) -> None:
    async with db:
        await store(db, name, *[value for value, _, _ in rows])
        five = [i for i, row in enumerate(rows) if row[1]]
        other = [i for i, row in enumerate(rows) if row[2]]
        everything = set(range(len(rows)))
        assert await ids(field.matches(condition)) == five
        assert await ids(field.matches(~condition)) == other
        assert await ids(~field.matches(condition)) == sorted(everything - {*five})
        assert await ids(~field.matches(~condition)) == sorted(everything - {*other})
        # `ne()` is the same as `~`, and a condition that everything meets still needs a value.
        amount = Card.amount if condition is FIVE else Item.units
        assert await ids(field.matches(amount.ne(5))) == other
        assert await ids(field.matches(condition | ~condition)) == sorted({*five, *other})


async def test_a_missing_field_inside_a_value_is_null(db: OdeemContext) -> None:
    async with db:
        await store(db, "item", None, {"s": "a"}, {"s": "a", "note": None}, {"s": "a", "note": "x"})
        assert await ids(Order.item.matches(Item.note.eq(None))) == [1, 2]
        assert await ids(Order.item.matches(Item.note.ne(None))) == [3]


async def test_a_discriminator_with_several_values(db: OdeemContext) -> None:
    async with db:
        values = [{"k": k, "a": 5} for k in ("cash", "coins", "card", ["cash"], ["cash", "coins"])]
        for name, field, stored in (
            ("p", Order.payment, values),
            ("t", Order.tries, [[value] for value in values]),
        ):
            await store(db, name, *stored)
            assert await ids(field.matches(Cash.amount.eq(5))) == [0, 1]
            assert await ids(field.matches(~Cash.amount.eq(6))) == [0, 1]
            assert await ids(field.matches(Cash.amount.eq(5), Cash.kind.eq("coins"))) == [1]


async def test_numbers_as_the_discriminator(db: OdeemContext) -> None:
    async with db:
        kinds: list[Any] = [1, 1.0, Int64(1), Decimal128("1"), True, "1", [1], 2]
        for name, field, one in (
            ("numbered", Order.numbered, lambda v: v),
            ("numbers", Order.numbers, lambda v: [v]),
        ):
            await store(db, name, *[one({"v": kind, "amount": 5}) for kind in kinds])
            assert await ids(field.matches(One.amount.eq(5))) == [0, 1, 2, 3]
            read = await Order.find().where(field.matches(One.amount.eq(5))).to_list()
            assert len(read) == 4


async def test_nested_values_belong_to_their_parent(db: OdeemContext) -> None:
    def item(sku: str, *marks: tuple[str, int], **more: Any) -> Any:
        return {"s": sku, "marks": [{"n": n, "age": age} for n, age in marks], **more}

    async with db:
        await store(
            db,
            "i",
            [item("a", ("x", 1)), item("b", ("y", 2))],
            [item("a", ("y", 1), ("x", 2))],
            [item("b", ("y", 2)), item("a", ("y", 2))],
        )
        both = Holder.name.eq("y"), Holder.age.eq(2)
        assert await ids(Order.items.matches(Item.sku.eq("a"), Item.marks.matches(*both))) == [2]
        assert await ids(Order.items.matches(Item.sku.eq("a"), ~Item.marks.matches(*both))) == [
            0,
            1,
        ]

        # A single value inside an item, and an item inside a single value.
        await store(
            db,
            "i",
            [item("a", holder={"n": "x"}), item("b", holder={"n": "y"})],
            [item("a", holder={"n": "y"})],
            [item("a", holder=[{"n": "y"}])],
            [item("a", holder=None)],
        )
        named = Item.holder.matches(Holder.name.eq("y"))
        assert await ids(Order.items.matches(Item.sku.eq("a"), named)) == [1]
        assert await ids(Order.items.matches(Item.sku.eq("a"), ~named)) == [0, 2, 3]
        await store(
            db,
            "p",
            {"k": "card", "items": [ITEM5], "holder": {"n": "y"}},
            {"k": "card", "items": [ITEM0], "holder": {"n": "y"}},
            {"k": ["card"], "items": [ITEM5], "holder": {"n": "y"}},
            {"k": "transfer", "items": [ITEM5], "holder": {"n": "y"}},
        )
        inside = Card.items.matches(ITEM), Card.holder.matches(Holder.name.eq("y"))
        assert await ids(Order.payment.matches(*inside)) == [0]
        assert await ids(Order.payment.matches(~inside[0], inside[1])) == [1]


async def test_a_value_reached_with_at_is_one_value(db: OdeemContext) -> None:
    """`at()` through a list does not let two items meet one condition each."""
    async with db:
        await store(
            db,
            "i",
            [{"s": "a", "holder": {"n": "x", "age": 2}}, {"s": "b", "holder": {"n": "y"}}],
            [{"s": "a", "holder": {"n": "x"}}, {"s": "b", "holder": {"n": "y", "age": 2}}],
            [{"s": "a", "marks": [{"n": "y"}, {"n": "x", "age": 2}]}],
            [{"s": "a", "marks": [{"n": "y", "age": 2}]}],
        )
        both = Holder.name.eq("y"), Holder.age.eq(2)
        assert await ids(Order.items.at(Item.holder).matches(*both)) == [1]
        assert await ids(Order.items.at(Item.marks).matches(*both)) == [3]
        await store(
            db,
            "item",
            {"s": "a", "holder": {"n": "y", "age": 2}},
            [{"holder": {"n": "y"}}, {"holder": {"age": 2}}],
        )
        assert await ids(Order.item.at(Item.holder).matches(*both)) == [0]


class Event(Model, collection="events"):
    id: Attr[int]
    kind: Attr[Annotated[str, Kind()]]
    items: Attr[list[Item]] = default_factory(list[Item])


class Click(Event, kind="click"):
    pass


class View(Event, kind="view"):
    pass


async def test_in_a_shared_collection(db: OdeemContext) -> None:
    async with db:
        await Click.insert(Click(id=1, items=[Item(sku="a", units=5)]))
        await View.insert(View(id=2, items=[Item(sku="a", units=5)]))
        assert await Click.find().where(Click.items.matches(ITEM)).count() == 1
        assert await Click.find().where(Event.items.matches(ITEM)).count() == 1
        assert await Event.find().where(Event.items.matches(ITEM)).count() == 2


async def test_both_fields_of_the_index_are_used(db: OdeemContext) -> None:
    async with db:
        await db.database["orders"].create_index([("i.s", 1), ("i.units", 1)])
        await store(db, "i", *[[{"s": "a", "units": u}, {"s": "b", "units": 9}] for u in range(50)])
        found = compiled(Order.items.matches(Item.sku.eq("a"), Item.units.gte(45)))
        plan = await db.database.command(
            "explain", {"find": "orders", "filter": found}, verbosity="executionStats"
        )
        stats = plan["executionStats"]
        assert stats["nReturned"] == 5
        assert stats["totalKeysExamined"] <= 6


async def test_the_same_as_filtering_in_python(db: OdeemContext) -> None:
    rng = random.Random(7)

    def method() -> Card | Transfer:
        amount = rng.randrange(3)
        return (
            Card(amount=amount, size=rng.randrange(3))
            if rng.random() < 0.7
            else Transfer(amount=amount)
        )

    orders = [
        Order(
            id=i,
            payment=method() if rng.random() < 0.8 else None,
            tries=[method() for _ in range(rng.randrange(4))],
        )
        for i in range(300)
    ]
    leaves: list[tuple[Any, Any]] = [
        (Card.amount.eq(1), lambda c: c.amount == 1),
        (Card.amount.gt(0), lambda c: c.amount > 0),
        (Card.size.ne(2), lambda c: c.size != 2),
        (Card.size.in_([0, 1]), lambda c: c.size in (0, 1)),
    ]

    def condition(depth: int) -> tuple[Any, Any]:
        if not depth or rng.random() < 0.3:
            return rng.choice(leaves)
        one, meets_one = condition(depth - 1)
        if rng.random() < 0.3:
            return ~one, lambda c: not meets_one(c)
        other, meets_other = condition(depth - 1)
        if rng.random() < 0.5:
            return one & other, lambda c: meets_one(c) and meets_other(c)
        return one | other, lambda c: meets_one(c) or meets_other(c)

    async with db:
        await Order.insert_many(orders)
        for _ in range(60):
            expr, meets = condition(3)

            def met(values: list[Any], meets: Any = meets) -> bool:
                return any(isinstance(v, Card) and meets(v) for v in values)

            assert await ids(Order.tries.matches(expr)) == [o.id for o in orders if met(o.tries)]
            assert await ids(~Order.payment.matches(expr)) == [
                o.id for o in orders if not met([o.payment])
            ]
