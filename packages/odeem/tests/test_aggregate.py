"""P6: typed groups and pipelines written by hand. See docs/design-docs/aggregations.md."""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from random import Random
from typing import Annotated, Any, Literal, NewType
from zoneinfo import ZoneInfo

import pytest
from bson import Decimal128, Int64
from odeem import (
    Attr,
    BsonName,
    Contract,
    Embedded,
    Group,
    Internal,
    Kind,
    Model,
    OdeemContext,
    Ref,
    count,
    default,
    default_factory,
    load_refs,
    transaction,
)
from odeem.errors import (
    InvalidModelError,
    InvalidQueryError,
    MultipleResultsError,
    NoActiveContextError,
    NotFoundError,
    NotLoadedError,
    StoredTypeError,
    UnknownKindError,
)
from pydantic import BaseModel, ValidationError

MADRID = ZoneInfo("Europe/Madrid")


class State(Enum):
    OPEN = "open"
    PAID = "paid"


class Customer(Model, collection="customers"):
    id: Attr[int]
    name: Attr[str]


class Address(Embedded):
    city: Attr[Annotated[str, BsonName("c")]]
    door: Attr[Annotated[int, Internal()]] = default(0)


class Line(Embedded):
    sku: Attr[str]
    quantity: Attr[Annotated[int, BsonName("q")]]
    marks: Attr[list[int]] = default_factory(list[int])


class Order(Model, collection="orders"):
    id: Attr[int]
    state: Attr[Annotated[State, BsonName("s")]] = default(State.OPEN)
    customer: Attr[Ref[Customer] | None] = default(None)
    total: Attr[Decimal] = default(Decimal(0))
    units: Attr[int] = default(1)
    rating: Attr[int | None] = default(None)
    coupon: Attr[str | None] = default(None)
    created_at: Attr[Annotated[datetime, BsonName("at")]] = default(
        datetime(2026, 1, 1, tzinfo=UTC)
    )
    address: Attr[Address | None] = default(None)
    lines: Attr[list[Line]] = default_factory(list[Line])
    tags: Attr[list[str]] = default_factory(list[str])
    paid: Attr[bool] = default(False)
    margin: Attr[Annotated[int, Internal()]] = default(0)


class ByState(Group[Order]):
    state: Attr[State] = Order.state.key()
    orders: Attr[int] = count()
    total: Attr[Decimal] = Order.total.sum()


class ByCustomerAndCoupon(Group[Order]):
    customer: Attr[Ref[Customer] | None] = Order.customer.key()
    coupon: Attr[str | None] = Order.coupon.key()
    orders: Attr[int] = count()


class Totals(Group[Order]):
    orders: Attr[int] = count()
    units: Attr[int] = Order.units.sum()
    average: Attr[float] = Order.units.avg()
    rating: Attr[float | None] = Order.rating.avg()
    price: Attr[Decimal] = Order.total.avg()
    first: Attr[datetime] = Order.created_at.min()
    last: Attr[datetime] = Order.created_at.max()
    coupon: Attr[str | None] = Order.coupon.max()


class BySku(Group[Order], unwind=Order.lines):
    sku: Attr[str] = Order.lines.at(Line.sku).key()
    quantity: Attr[int] = Order.lines.at(Line.quantity).sum()
    lines: Attr[int] = count()


class ByTag(Group[Order], unwind=Order.tags):
    tag: Attr[str] = Order.tags.key()
    orders: Attr[int] = count()


class ByCity(Group[Order]):
    city: Attr[str | None] = Order.address.at(Address.city).nullable().key()
    orders: Attr[int] = count()


# --------------------------------------------------------------------------- no server


def _required(name: str, value: str, *types: str) -> dict[str, Any]:
    wrong = {"$toInt": {"$concat": [f"odeem {name}: ", {"$type": value}]}}
    return {"$cond": [{"$in": [{"$type": value}, list(types)]}, value, wrong]}


def test_one_key_compiles_to_group_and_project() -> None:
    query = (
        Order.find()
        .where(Order.units.gt(1))
        .group(ByState)
        .where(ByState.orders.gte(2))
        .sort(ByState.total.desc(), ByState.state.asc())
        .skip(1)
        .limit(3)
    )
    command = query.compile()
    total = _required("total", "$total", "decimal")
    assert command.collection == "orders"
    assert command.pipeline == (
        {"$match": {"units": {"$gt": 1}}},
        {"$group": {"_id": "$s", "orders": {"$sum": 1}, "total": {"$sum": total}}},
        {"$project": {"_id": 0, "state": "$_id", "orders": 1, "total": 1}},
        {"$match": {"orders": {"$gte": 2}}},
        {"$sort": {"total": -1, "state": 1}},
        {"$skip": 1},
        {"$limit": 3},
    )


def test_missing_is_null_in_several_keys() -> None:
    group = Order.find().group(ByCustomerAndCoupon).compile().pipeline[0]["$group"]
    assert group["_id"] == {
        "customer": {"$ifNull": ["$customer", None]},
        "coupon": {"$ifNull": ["$coupon", None]},
    }


def test_no_key_is_a_single_group() -> None:
    assert Order.find().group(Totals).compile().pipeline[0]["$group"]["_id"] is None


def test_unwind_goes_first_and_uses_bson_names() -> None:
    check, unwind, group, project = Order.find().group(BySku).compile().pipeline
    assert check == {"$set": {"lines": _required("*", "$lines", "array")}}
    assert unwind == {"$unwind": "$lines"}
    assert group == {
        "$group": {
            "_id": "$lines.sku",
            "quantity": {"$sum": _required("quantity", "$lines.q", "int", "long")},
            "lines": {"$sum": 1},
        }
    }
    # A total that does not fit in 64 bits fails before anything can be filtered by it.
    assert project["$project"]["quantity"] == _required("quantity=", "$quantity", "int", "long")


def test_trunc() -> None:
    class Weekly(Group[Order]):
        week: Attr[datetime] = Order.created_at.trunc("week", MADRID)

    class Daily(Group[Order]):
        day: Attr[datetime] = Order.created_at.trunc("day")

    def key(group: type[Group[Any]]) -> Any:
        return Order.find().group(group).compile().pipeline[0]["$group"]["_id"]["$dateTrunc"]

    date = _required("week", "$at", "date")
    week = {"date": date, "unit": "week", "timezone": "Europe/Madrid", "startOfWeek": "monday"}
    assert key(Weekly) == week
    assert key(Daily) == {
        "date": _required("day", "$at", "date"),
        "unit": "day",
        "timezone": "UTC",
    }
    wrong: Any = "days"
    with pytest.raises(InvalidQueryError, match="unit"):
        Order.created_at.trunc(wrong)
    wrong = "Europe/Madrid"
    with pytest.raises(InvalidQueryError, match="ZoneInfo"):
        Order.created_at.trunc("day", wrong)


def test_limit_before_and_after_the_group() -> None:
    query = Order.find().sort(Order.units.desc()).limit(10).group(ByState).limit(1)
    names = [next(iter(stage)) for stage in query.compile().pipeline]
    assert names == ["$sort", "$limit", "$group", "$project", "$limit"]


def test_queries_are_immutable_and_do_not_share_the_command() -> None:
    query = Order.find().group(ByState)
    before = query.compile()
    query.where(ByState.orders.gt(1)).limit(1)
    assert query.compile() == before
    before.pipeline[0]["$group"]["_id"] = "$other"
    assert query.compile() != before


def test_values_are_never_operators() -> None:
    query = Order.find().group(ByTag).where(ByTag.tag.eq("$total"))
    assert query.compile().pipeline[-1] == {"$match": {"tag": {"$eq": "$total"}}}
    hostile: Any = {"$gt": ""}
    with pytest.raises(InvalidQueryError):
        Order.find().group(ByTag).where(ByTag.tag.eq(hostile)).compile()


def test_a_result_needs_every_field() -> None:
    assert ByTag(tag="a", orders=1).tag == "a"
    with pytest.raises(ValidationError):
        ByTag.model_validate({"tag": "a"})


def test_a_group_can_be_extended() -> None:
    class WithUnits(ByState):
        units: Attr[int] = Order.units.sum()

    assert list(WithUnits.model_fields) == ["state", "orders", "total", "units"]
    group = Order.find().group(WithUnits).compile().pipeline[0]["$group"]
    assert group["units"] == {"$sum": _required("units", "$units", "int", "long")} and group[
        "orders"
    ] == {"$sum": 1}


class Other(Model):
    id: Attr[int]


def _declare(tp: Any, value: Any, **options: Any) -> Callable[[], object]:
    source: Any = Group[Order]
    body = {"__annotations__": {"x": Attr[tp]}, "x": value, "__module__": __name__}
    return lambda: type(source)("Wrong", (source,), body, **options)


@pytest.mark.parametrize(
    ("declare", "message"),
    [
        (_declare(int, Other.id.key()), "does not belong"),
        (_declare(str, Order.units.key()), "does not match"),
        (_declare(int, Order.units.avg()), "does not match"),
        (_declare(int, Order.rating.max()), "does not match"),
        (_declare(float, Order.rating.avg()), "does not match"),
        (_declare(str, Order.tags.key()), "in a list"),
        (_declare(int, Order.lines.at(Line.quantity).sum()), "in a list"),
        (_declare(int, Order.lines.at(Line.quantity).sum(), unwind=Order.tags), "in a list"),
        (
            _declare(int, Order.lines.at(Line.marks).key(), unwind=Order.lines),
            "in a list",
        ),
        (_declare(Line, Order.lines.key(), unwind=Order.lines), "not a single value"),
        (_declare(Address | None, Order.address.key()), "not a single value"),
        (_declare(int, count(), unwind=Order.units), "needs a list"),
        (_declare(int, Order.margin.sum()), "internal"),
        (_declare(int, Order.address.at(Address.door).max()), "internal"),
        (_declare(bool, Order.paid.max()), None),
        (_declare(int, 3), "say how to obtain it"),
        (_declare(int, Order.units.sum(), unwind=Order.lines), "once for each item"),
        (_declare(float, Order.units.avg(), unwind=Order.lines), "once for each item"),
        (_declare(int, Order.units.max(), unwind=Order.lines), None),
        (_declare(int, Order.units.nullable().max()), "does not match"),
        (_declare(Annotated[int, BsonName("_id")], count()), "_id"),
        (_declare(Annotated[int, BsonName("_id")], Order.units.key()), "_id"),
    ],
)
def test_wrong_declarations_fail_when_defined(
    declare: Callable[[], object], message: str | None
) -> None:
    if message is None:
        declare()
        return
    with pytest.raises(InvalidModelError, match=message):
        declare()


def test_a_result_is_never_stored_as_the_identity() -> None:
    class Renamed(Group[Order]):
        id: Attr[int] = count()  # Only the identity of a `Model` is stored as `_id`.

    assert Order.find().group(Renamed).compile().pipeline[0] == {
        "$group": {"_id": None, "id": {"$sum": 1}}
    }
    # A class that gives the name to the one that inherits it, with one key and with several.
    for base in (ByState, ByCustomerAndCoupon):
        annotations = {"x": Attr[Annotated[int, BsonName("_id")]]}
        body = {"__annotations__": annotations, "x": count(), "__module__": __name__}
        with pytest.raises(InvalidModelError, match="_id"):
            type(base)("Inherits", (base,), body)


UserId = NewType("UserId", int)


class Level(Enum):
    LOW = 1
    TOP = "top"


def test_accepted_types() -> None:
    class Kinds(Model):
        id: Attr[int]
        name: Attr[Literal["a", 1] | None]
        user: Attr[UserId]
        level: Attr[Level]
        ratio: Attr[float]

    def types(ref: Any, tp: Any) -> Any:
        source: Any = Group[Kinds]
        body = {"__annotations__": {"x": Attr[tp]}, "x": ref.max(), "__module__": __name__}
        group = type(source)("Accepted", (source,), body)
        return Kinds.find().group(group).compile().pipeline[0]["$group"]["x"]["$max"]["$cond"][0]

    def among(path: str, *names: str) -> dict[str, Any]:
        return {"$in": [{"$type": path}, list(names)]}

    numbers = ("int", "long")
    name: Any = Literal["a", 1] | None
    assert types(Kinds.name, name) == among("$name", "string", *numbers, "null", "missing")
    assert types(Kinds.user, UserId) == among("$user", *numbers)
    assert types(Kinds.level, Level) == among("$level", *numbers, "string")
    assert types(Kinds.ratio, float) == among("$ratio", "double", *numbers)


def test_only_numbers_are_added() -> None:
    untyped: Any = Order
    for ref in (untyped.paid, untyped.coupon, untyped.created_at):
        with pytest.raises(InvalidModelError, match="is not an int"):
            _declare(int, ref.sum())()
    with pytest.raises(InvalidModelError, match="needs a datetime"):
        _declare(datetime, untyped.coupon.trunc("day"))()


def test_internal_is_deliberate() -> None:
    class Margin(Group[Order], internal=True):
        margin: Attr[int] = Order.margin.sum()

    assert Order.find().group(Margin).compile()


class OrderState(Contract[Order]):
    state: State


def test_wrong_queries() -> None:
    class Unbound(Group[Any]):
        n: Attr[int] = count()

    with pytest.raises(InvalidQueryError, match="not a group of Other"):
        Other.find().group(ByState)
    with pytest.raises(InvalidQueryError, match="not a group of Order"):
        Order.find().group(Unbound)
    with pytest.raises(InvalidQueryError, match="select"):
        Order.find().select(OrderState).group(ByState).compile()
    foreign: Any = ByTag
    with pytest.raises(InvalidQueryError, match="does not belong"):
        Order.find().group(ByState).sort(foreign.tag.asc())
    with pytest.raises(InvalidQueryError, match="does not belong"):
        Order.find().group(ByState).where(foreign.tag.eq("a"))


class Row(BaseModel):
    name: str
    total: Decimal


def test_pipeline_compiles_after_the_query() -> None:
    stages = [{"$match": {"total": {"$gt": Decimal("1.5")}, "s": State.PAID}}]
    command = Order.find().where(Order.units.eq(1)).limit(5).aggregate(stages, Row).compile()
    assert command.pipeline == (
        {"$match": {"units": {"$eq": 1}}},
        {"$limit": 5},
        {"$match": {"total": {"$gt": Decimal128("1.5")}, "s": "paid"}},
    )


@pytest.mark.parametrize(
    "stage", [{"$out": "x"}, {"$merge": {"into": "x"}}, {}, {"match": {}}, {"$changeStream": {}}]
)
def test_pipeline_rejects_writes_and_wrong_stages(stage: dict[str, Any]) -> None:
    with pytest.raises(InvalidQueryError):
        Order.find().aggregate([stage], Row)


def test_pipeline_does_not_share_its_stages() -> None:
    stage: dict[str, Any] = {"$match": {"s": {"$in": ["paid"]}}}
    query = Order.find().aggregate([stage], Row)
    stage["$match"]["s"]["$in"].append("open")
    query.compile().pipeline[0]["$match"]["s"]["$in"].append("open")
    assert query.compile().pipeline == ({"$match": {"s": {"$in": ["paid"]}}},)


def test_pipeline_rejects_a_contract() -> None:
    with pytest.raises(InvalidQueryError, match="contract"):
        Order.find().aggregate([], OrderState)


# --------------------------------------------------------------------------- MongoDB


async def _orders(db: OdeemContext) -> None:
    ada, bob = Ref(Customer, 1), Ref(Customer, 2)
    for customer in (Customer(id=1, name="Ada"), Customer(id=2, name="Bob")):
        await Customer.insert(customer, using=db)
    lines = [Line(sku="a", quantity=2), Line(sku="b", quantity=1)]
    late = datetime(2026, 1, 31, 23, 30, tzinfo=UTC)  # Already February in Madrid.
    for order in (
        Order(id=1, customer=ada, total=Decimal("1.10"), units=1, tags=["x", "y"], lines=lines),
        Order(id=2, customer=ada, total=Decimal("2.20"), units=2, rating=4, created_at=late),
        Order(id=3, state=State.PAID, customer=bob, units=6, coupon="C", lines=lines[:1]),
        Order(id=4, address=Address(city="Vigo"), tags=["x"], rating=5),
    ):
        await Order.insert(order, using=db)


async def test_group(db: OdeemContext) -> None:
    await _orders(db)
    async with db:
        rows = await Order.find().group(ByState).sort(ByState.orders.desc()).to_list()
        assert rows == [
            ByState(state=State.OPEN, orders=3, total=Decimal("3.30")),
            ByState(state=State.PAID, orders=1, total=Decimal(0)),
        ]
        few = Order.find().group(ByState).where(ByState.total.gt(Decimal(1)))
        assert (await few.one()).state is State.OPEN
        with pytest.raises(MultipleResultsError):
            await Order.find().group(ByState).one()


async def test_totals(db: OdeemContext) -> None:
    await _orders(db)
    async with db:
        assert await Order.find().group(Totals).one() == Totals(
            orders=4,
            units=10,
            average=2.5,
            rating=4.5,
            price=Decimal("0.825"),
            first=datetime(2026, 1, 1, tzinfo=UTC),
            last=datetime(2026, 1, 31, 23, 30, tzinfo=UTC),
            coupon="C",
        )
        assert (await Order.find().where(Order.id.eq(1)).group(Totals).one()).rating is None
        nothing = Order.find().where(Order.id.eq(9)).group(Totals)
        assert await nothing.one_or_none() is None
        with pytest.raises(NotFoundError):
            await nothing.one()


async def test_null_and_missing_are_the_same_group(db: OdeemContext) -> None:
    await _orders(db)
    await db.database["orders"].update_one({"_id": 4}, {"$unset": {"customer": "", "coupon": ""}})
    await db.database["orders"].update_one({"_id": 1}, {"$set": {"customer": None}})
    async with db:
        rows = await Order.find().group(ByCustomerAndCoupon).to_list()
        assert {(r.customer, r.coupon): r.orders for r in rows} == {
            (None, None): 2,
            (Ref(Customer, 1), None): 1,
            (Ref(Customer, 2), "C"): 1,
        }
        loaded = await load_refs(r.customer for r in rows)
        assert {c.name for c in loaded.values()} == {"Ada", "Bob"}


async def test_null_that_was_not_declared_fails(db: OdeemContext) -> None:
    class City(Group[Order]):
        # Declaring it as null is not enough: `nullable()` says that the stored one may be.
        city: Attr[str | None] = Order.address.at(Address.city).key()

    await _orders(db)
    async with db:
        rows = await Order.find().group(ByCity).to_list()
        assert {r.city: r.orders for r in rows} == {None: 3, "Vigo": 1}
        with pytest.raises(
            StoredTypeError, match=r"City.city: Order.address.city is null or missing"
        ):
            await Order.find().group(City).to_list()
        placed = Order.find().where(Order.address.ne(None)).group(City)
        assert (await placed.one()).city == "Vigo"


async def test_unwind(db: OdeemContext) -> None:
    await _orders(db)
    async with db:
        assert await Order.find().group(BySku).sort(BySku.sku.asc()).to_list() == [
            BySku(sku="a", quantity=4, lines=2),
            BySku(sku="b", quantity=1, lines=1),
        ]
        rows = await Order.find().group(ByTag).to_list()
        assert {r.tag: r.orders for r in rows} == {"x": 2, "y": 1}


async def test_months_start_in_their_time_zone(db: OdeemContext) -> None:
    class Monthly(Group[Order]):
        month: Attr[datetime] = Order.created_at.trunc("month", MADRID)
        orders: Attr[int] = count()

    await _orders(db)
    async with db:
        rows = await Order.find().group(Monthly).sort(Monthly.month.asc()).to_list()
    assert [(r.month.astimezone(MADRID).isoformat(), r.orders) for r in rows] == [
        ("2026-01-01T00:00:00+01:00", 3),
        ("2026-02-01T00:00:00+01:00", 1),
    ]


async def test_a_sum_that_overflows_fails(db: OdeemContext) -> None:
    class Units(Group[Order]):
        coupon: Attr[str | None] = Order.coupon.key()
        orders: Attr[int] = count()
        units: Attr[int] = Order.units.sum()

    top = 2**63 - 1
    stored = [("over", top), ("over", 1), ("back", top), ("back", top), ("back", -top), ("one", 5)]
    async with db:
        for number, (coupon, units) in enumerate(stored):
            await Order.insert(Order(id=number, coupon=coupon, units=units))
        query = Order.find().group(Units)
        for wrong in (
            query,
            query.where(Units.units.lt(10)),
            query.sort(Units.units.asc()).limit(1),
        ):
            with pytest.raises(StoredTypeError, match=r"sum of Order.units exceeds 64 bits"):
                await wrong.to_list()
        rows = await query.where(Units.coupon.ne("over")).to_list()
        assert {r.coupon: r.units for r in rows} == {"back": top, "one": 5}


async def _damage(db: OdeemContext, field: str, value: Any) -> None:
    change = {"$unset": {field: ""}} if value is ... else {"$set": {field: value}}
    await db.database["orders"].update_one({"_id": 4}, change)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("units", "2", "Totals.units: Order.units is stored as string"),
        ("units", 2.0, "Totals.units: Order.units is stored as double"),
        ("units", None, "Totals.units: Order.units is null or missing"),
        ("units", ..., "Totals.units: Order.units is missing"),
        ("units", [2], "Totals.units: Order.units is stored as array"),
        ("total", 1, "Totals.price: Order.total is stored as int"),
        ("total", 1.5, "Totals.price: Order.total is stored as double"),
        ("at", "2026-01-01", "Totals.first: Order.created_at is stored as string"),
        ("coupon", 3, "Totals.coupon: Order.coupon is stored as int"),
        ("rating", None, None),
        ("rating", ..., None),
        ("units", Int64(2), None),
    ],
)
async def test_a_wrong_operand_fails(
    db: OdeemContext, field: str, value: Any, message: str | None
) -> None:
    await _orders(db)
    await _damage(db, field, value)
    async with db:
        query = Order.find().group(Totals)
        if message is None:
            assert (await query.one()).orders == 4
            return
        with pytest.raises(StoredTypeError) as error:
            await query.one()
        # Two fields use the same one, and MongoDB does not say which is checked first.
        assert message.split(": ")[1] in str(error.value)
        assert (await Order.find().where(Order.id.ne(4)).group(Totals).one()).orders == 3


async def test_a_filter_does_not_hide_a_wrong_operand(db: OdeemContext) -> None:
    await _orders(db)
    await _damage(db, "total", "9.99")
    await _damage(db, "s", "paid")
    query = Order.find().group(ByState)
    async with db:
        for hidden in (
            query.where(ByState.orders.gt(5)),
            query.sort(ByState.orders.desc()).limit(1),
            query.limit(1),
        ):
            with pytest.raises(StoredTypeError) as error:
                await hidden.to_list()
            assert "9.99" not in str(error.value)
        # A filter on a key chooses documents, so the wrong one is not read.
        assert (await query.where(ByState.state.eq(State.OPEN)).one()).orders == 2


async def test_a_wrong_operand_aborts_the_transaction(db: OdeemContext) -> None:
    await _orders(db)
    await _damage(db, "units", "2")
    with pytest.raises(StoredTypeError):
        async with db, transaction():
            await Order.insert(Order(id=9))
            await Order.find().group(Totals).one()
    async with db:
        assert await Order.find().count() == 4


async def test_keys_are_not_converted(db: OdeemContext) -> None:
    class ByUnits(Group[Order]):
        units: Attr[int] = Order.units.key()
        orders: Attr[int] = count()

    class ByTotal(Group[Order]):
        total: Attr[Decimal] = Order.total.key()

    await _orders(db)
    query = Order.find().group(ByUnits)
    async with db:
        for equal in (2.0, Decimal128("2"), Int64(2)):
            await _damage(db, "units", equal)
            assert {r.units: r.orders for r in await query.to_list()} == {1: 1, 2: 2, 6: 1}
        for wrong in ("2", 2.5, True, ..., None):
            await _damage(db, "units", wrong)
            with pytest.raises(StoredTypeError, match=r"ByUnits.units: Order.units is"):
                await query.to_list()
            assert (await query.where(ByUnits.units.eq(2)).one()).orders == 1
        for total, valid in ((3, True), (0.5, True), (0.1, False), ("1", False)):
            await _damage(db, "total", total)
            totals = Order.find().where(Order.id.eq(4)).group(ByTotal)
            if valid:
                assert (await totals.one()).total == Decimal(total)
            else:
                with pytest.raises(StoredTypeError):
                    await totals.one()


class Items(Group[Order], unwind=Order.lines):
    items: Attr[int] = count()


class Marks(Group[Order], unwind=Order.tags):
    last: Attr[str] = Order.tags.max()


ITEM = {"sku": "a", "q": 1, "marks": []}


@pytest.mark.parametrize(
    ("stored", "found"),
    [
        ([], None),
        (ITEM, "stored as object"),
        (7, "stored as int"),
        ("x", "stored as string"),
        (None, "is null or missing"),
        (..., "is missing"),
        ([ITEM, 7], "stored as int"),
        ([ITEM, None], "is null or missing"),
        ([[ITEM]], "stored as array"),
    ],
)
async def test_only_a_list_is_unwound(db: OdeemContext, stored: Any, found: str | None) -> None:
    await _orders(db)
    await _damage(db, "lines", stored)
    async with db:
        if found is None:
            assert (await Order.find().group(Items).one()).items == 3
            assert len(await Order.find().group(BySku).to_list()) == 2
            return
        with pytest.raises(StoredTypeError, match=f"Order.lines, or an item of it, .*{found}"):
            await Order.find().group(Items).one()
        with pytest.raises(StoredTypeError):  # Here it is the operand that finds a wrong item.
            await Order.find().group(BySku).to_list()
        await _damage(db, "tags", stored)
        with pytest.raises(StoredTypeError):
            await Order.find().group(Marks).one()


class Basket(Embedded):
    lines: Attr[list[Line | None] | None] = default(None)


class Cart(Model, collection="carts"):
    id: Attr[int]
    basket: Attr[Basket | None] = default(None)


class CartItems(Group[Cart], unwind=Cart.basket.at(Basket.lines).nullable()):
    items: Attr[int] = count()


async def test_a_nested_list_that_may_be_null(db: OdeemContext) -> None:
    carts = db.database["carts"]
    query = Cart.find().group(CartItems)
    await carts.insert_many(
        [
            {"_id": 1},
            {"_id": 2, "basket": None},
            {"_id": 3, "basket": {}},
            {"_id": 4, "basket": {"lines": None}},
            {"_id": 5, "basket": {"lines": [ITEM, None]}},
        ]
    )
    async with db:
        assert (await query.one()).items == 2
        for wrong in (7, [], [{"lines": [ITEM]}], {"lines": ITEM}, {"lines": [7]}):
            await carts.replace_one({"_id": 1}, {"basket": wrong})
            with pytest.raises(StoredTypeError):
                await query.one()


async def test_nullable_accepts_no_other_parent(db: OdeemContext) -> None:
    class Last(Group[Order]):
        city: Attr[str | None] = Order.address.at(Address.city).nullable().max()

    await _orders(db)
    async with db:
        assert (await Order.find().group(Last).one()).city == "Vigo"
        for wrong in (7, [{"c": "Vigo"}]):
            await _damage(db, "address", wrong)
            for group in (Last, ByCity):
                with pytest.raises(StoredTypeError, match=r"Order.address.city"):
                    await Order.find().group(group).to_list()


async def test_partial_totals_of_decimal_are_rounded(db: OdeemContext) -> None:
    async with db:
        for number, total in enumerate(("1E+40", "1", "-1E+40")):
            await Order.insert(Order(id=number, total=Decimal(total)))
        # The limit that the guide documents: MongoDB does not say that it rounded.
        assert (await Order.find().group(ByState).one()).total == 0


async def test_groups_follow_the_collation(db: OdeemContext) -> None:
    class Highest(Group[Order]):
        coupon: Attr[str | None] = Order.coupon.max()

    class ByCoupon(Group[Order]):
        coupon: Attr[str | None] = Order.coupon.key()
        orders: Attr[int] = count()

    async def fill() -> None:
        for number, coupon in enumerate(("a", "A", "B")):
            await Order.insert(Order(id=number, coupon=coupon))

    async with db:
        await fill()
        assert len(await Order.find().group(ByCoupon).to_list()) == 3
        assert (await Order.find().group(Highest).one()).coupon == "a"
        await db.database.drop_collection("orders")
        await db.database.create_collection("orders", collation={"locale": "en", "strength": 2})
        await fill()
        same = Order.find().group(ByCoupon).where(ByCoupon.coupon.eq("a"))
        assert (await same.one()).orders == 2
        assert (await Order.find().group(Highest).one()).coupon == "B"


async def test_days_when_the_clock_changes(db: OdeemContext) -> None:
    for zone, changes in (
        (MADRID, [datetime(2026, 3, 29), datetime(2026, 10, 25)]),
        (ZoneInfo("America/New_York"), [datetime(2026, 3, 8), datetime(2026, 11, 1)]),
    ):

        class Daily(Group[Order]):
            day: Attr[datetime] = Order.created_at.trunc("day", zone)
            orders: Attr[int] = count()

        async with db:
            await db.database.drop_collection("orders")
            expected: dict[datetime, int] = {}
            number = 0
            for change in changes:
                start = change.replace(tzinfo=UTC).timestamp() - 24 * 3600
                for hour in range(72):
                    at = datetime.fromtimestamp(start + hour * 3600, UTC)
                    local = at.astimezone(zone).replace(hour=0, minute=0, fold=0)
                    midnight = local.astimezone(UTC)
                    expected[midnight] = expected.get(midnight, 0) + 1
                    await Order.insert(Order(id=number, created_at=at))
                    number += 1
            assert {23, 25} <= set(expected.values())
            rows = await Order.find().group(Daily).to_list()
            assert {r.day: r.orders for r in rows} == expected


class Report(Group[Order]):
    coupon: Attr[str | None] = Order.coupon.key()
    orders: Attr[int] = count()
    units: Attr[int] = Order.units.sum()
    lowest: Attr[int] = Order.units.min()
    mean: Attr[float] = Order.units.avg()
    total: Attr[Decimal] = Order.total.sum()
    highest: Attr[int | None] = Order.rating.max()


@pytest.mark.parametrize("seed", range(12))
async def test_every_group_is_right_or_fails(db: OdeemContext, seed: int) -> None:
    """Compared with a calculation in Python, where numbers do not lose digits."""
    random = Random(seed)
    damaged = seed % 2 == 1
    top = 2**62 if seed % 3 == 0 else 1000

    def order(number: int) -> dict[str, Any]:
        return {
            "_id": number,
            "coupon": random.choice(["a", "b", None]),
            "units": Int64(random.randint(-top, top)),
            "total": Decimal128(Decimal(random.randint(-(10**15), 10**15)).scaleb(-3)),
            "rating": random.choice([None, 1, 2, 3]),
        }

    documents = [order(n) for n in range(30)]
    if damaged:
        field = random.choice(["units", "total", "rating"])
        documents[random.randrange(30)][field] = random.choice(["1", 1.5, True, [1], {"x": 1}])
    if random.random() < 0.5:
        del documents[0]["coupon"], documents[1]["rating"]
    groups: dict[Any, list[dict[str, Any]]] = {}
    for document in documents:
        groups.setdefault(document.get("coupon"), []).append(document)
    await db.database["orders"].insert_many(documents)
    async with db:
        if damaged or any(abs(sum(d["units"] for d in g)) >= 2**63 for g in groups.values()):
            with pytest.raises(StoredTypeError):
                await Order.find().group(Report).to_list()
            return
        rows = {r.coupon: r for r in await Order.find().group(Report).to_list()}
    assert rows.keys() == groups.keys()
    for key, group in groups.items():
        row, units = rows[key], [int(d["units"]) for d in group]
        ratings = [r for d in group if (r := d.get("rating")) is not None]
        assert (row.orders, row.units, row.lowest) == (len(group), sum(units), min(units))
        assert row.total == sum(d["total"].to_decimal() for d in group)
        assert row.highest == max(ratings, default=None)
        assert row.mean == pytest.approx(sum(units) / len(units), rel=1e-12)


async def test_only_keys_reads_the_index(db: OdeemContext) -> None:
    class Coupons(Group[Order]):
        coupon: Attr[str | None] = Order.coupon.key()

    await _orders(db)
    await db.database["orders"].create_index("coupon")
    async with db:
        query = Order.find().group(Coupons)
        assert {r.coupon for r in await query.to_list()} == {None, "C"}
        assert "DISTINCT_SCAN" in str(await query.explain())


class Event(Model, collection="events"):
    id: Attr[int]
    kind: Attr[Annotated[str, Kind()]]
    user: Attr[str]


class Click(Event, kind="click"):
    x: Attr[int]


class View(Event, kind="view"):
    pass


class ByKind(Group[Event]):
    kind: Attr[str] = Event.kind.key()
    events: Attr[int] = count()


class Clicks(Group[Click]):
    kind: Attr[Literal["click"]] = Click.kind.key()
    x: Attr[int] = Click.x.max()


async def test_kinds(db: OdeemContext) -> None:
    async with db:
        await Click.insert(Click(id=1, kind="click", user="a", x=5))
        await View.insert(View(id=2, kind="view", user="a"))
        rows = await Event.find().group(ByKind).sort(ByKind.kind.asc()).to_list()
        assert [(r.kind, r.events) for r in rows] == [("click", 1), ("view", 1)]
        assert [r.kind for r in await View.find().group(ByKind).to_list()] == ["view"]
        assert (await Click.find().group(Clicks).one()).x == 5
        everything = await Event.find().aggregate([{"$sort": {"_id": 1}}], Event).to_list()
        assert [type(e) for e in everything] == [Click, View]
        assert await Click.find().aggregate([{"$limit": 5}], Click).one() == everything[0]


async def test_unknown_kinds(db: OdeemContext) -> None:
    async with db:
        await Click.insert(Click(id=1, kind="click", user="a", x=5))
        await View.insert(View(id=2, kind="view", user="b"))
        groups = Event.find().sort(Event.id.asc())
        by_hand: list[dict[str, Any]] = [{"$count": "n"}]

        class Total(BaseModel):
            n: int

        for number, kind in ((3, "future"), (4, 7), (5, ["click"]), (6, ...)):
            unknown = {"_id": number, "user": "c"} | ({} if kind is ... else {"kind": kind})
            await db.database["events"].insert_one(unknown)
            with pytest.raises(UnknownKindError):
                await groups.group(ByKind).to_list()
            with pytest.raises(UnknownKindError):
                await groups.aggregate(by_hand, Total).one()
            # Only the documents that the query chooses matter.
            assert len(await groups.limit(2).group(ByKind).to_list()) == 2
            known = groups.where(Event.user.in_(["a", "b"]))
            assert (await known.aggregate(by_hand, Total).one()).n == 2
            assert (await groups.any_kind().aggregate(by_hand, Total).one()).n == 3
            await db.database["events"].delete_one({"_id": number})


async def test_external_values_in_a_pipeline_by_hand(db: OdeemContext) -> None:
    class Found(BaseModel):
        text: str

    await _orders(db)
    await _damage(db, "coupon", "$total")
    stages: list[dict[str, Any]] = [
        {"$match": {"coupon": {"$eq": "$total"}}},
        {"$project": {"_id": 0, "text": {"$concat": ["$coupon", {"$literal": "$s"}]}}},
    ]
    async with db:
        assert (await Order.find().aggregate(stages, Found).one()).text == "$total$s"
        stages[0] = {"$match": {"coupon": {"$eq": {"$gt": ""}}}}
        assert await Order.find().aggregate(stages, Found).to_list() == []


async def test_pipeline(db: OdeemContext) -> None:
    await _orders(db)
    join = {"from": "customers", "localField": "customer", "foreignField": "_id", "as": "c"}
    stages: list[dict[str, Any]] = [
        {"$group": {"_id": "$customer", "total": {"$sum": "$total"}}},
        {"$lookup": join | {"localField": "_id"}},
        {"$project": {"_id": 0, "name": {"$first": "$c.name"}, "total": 1}},
    ]
    async with db:
        query = Order.find().where(Order.customer.ne(None)).aggregate(stages, Row)
        rows = {r.name: r.total for r in await query.to_list()}
        assert rows == {"Ada": Decimal("3.30"), "Bob": Decimal(0)}
        assert await query.explain()

        biggest = Order.find().aggregate([{"$sort": {"units": -1}}, {"$limit": 1}], Order)
        order = await biggest.one()
        assert order == await Order.find().where(Order.id.eq(3)).one()
        order.units = 1
        with pytest.raises(NotLoadedError):
            await order.save()


async def test_same_scope_as_the_rest(db: OdeemContext, db_b: OdeemContext) -> None:
    with pytest.raises(NoActiveContextError):
        await Order.find().group(Totals).one()
    await _orders(db)
    assert (await Order.find().group(Totals).one(using=db)).orders == 4
    async with db_b:
        assert await Order.find().group(Totals).to_list() == []
    async with db, transaction():
        await Order.insert(Order(id=9))
        assert (await Order.find().group(Totals).one()).orders == 5
