"""Updates that would leave a document that cannot be read, against a real MongoDB."""

import asyncio
import itertools
import math
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

import pytest
from annotated_types import Ge, Interval
from bson import Decimal128, Int64
from odeem import (
    Attr,
    BsonName,
    Embedded,
    Kind,
    Model,
    OdeemContext,
    Revision,
    default,
    default_factory,
    transaction,
)
from odeem.errors import InvalidQueryError, RevisionConflictError, UnknownFieldsError
from pydantic import AfterValidator, AllowInfNan, Field, TypeAdapter, ValidationError
from pymongo.errors import WriteError

NOW = datetime(2026, 1, 2, tzinfo=UTC)

type Balance = Annotated[int, Field(ge=0, le=100, description="In euros")]


class Address(Embedded):
    city: Attr[Annotated[str, BsonName("c")]]
    street: Attr[str]
    visits: Attr[Annotated[int, Field(ge=1)]] = default(5)


class Preferences(Embedded):
    theme: Attr[str] = default("light")
    size: Attr[int] = default(12)


class Profile(Embedded):
    bio: Attr[str] = default("")
    address: Attr[Annotated[Address | None, BsonName("a")]] = default(None)
    home: Attr[Address]


class Account(Model, collection="accounts"):
    id: Attr[str]
    balance: Attr[Balance]
    credit: Attr[Annotated[int, Field(ge=5)] | None] = default(10)
    opens: Attr[int] = default(0)
    ratio: Attr[Annotated[float, Field(gt=0, lt=1)]] = default(0.5)
    money: Attr[Annotated[Decimal, Field(ge=0)]] = default(Decimal(0))
    price: Attr[Decimal] = default(Decimal(0))
    pairs: Attr[Annotated[int, Field(multiple_of=2)]] = default(0)
    level: Attr[Literal[1, 2]] = default(1)
    even: Attr[Annotated[int, AfterValidator(lambda value: value)]] = default(0)
    address: Attr[Annotated[Address | None, BsonName("adr")]] = default(None)
    preferences: Attr[Preferences] = default_factory(Preferences)
    profile: Attr[Profile | None] = default(None)


def update(key: str = "a") -> Any:
    return Account.update().where(Account.id.eq(key))


async def stored(db: OdeemContext, key: str = "a") -> Any:
    return await db.database["accounts"].find_one({"_id": key})


# ----------------------------------------------------------------------- increments


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (Account.balance, -1),
        (Account.balance, 1),
        (Account.credit, -1),
        # A document without the field would store 1, although it reads as 10.
        (Account.credit, 1),
        (Account.credit, 0),
        (Account.ratio, 0.1),
        (Account.ratio, math.nan),
        (Account.money, Decimal(-1)),
        # `address` may be missing, and `visits` too.
        (Account.address.at(Address.visits), -1),
    ],
)
def test_an_increment_towards_a_limit_says_what_to_do(field: Any, value: Any) -> None:
    with pytest.raises(InvalidQueryError, match='limits="check"') as caught:
        update().inc(field, value).compile(now=NOW)
    assert str(value) not in str(caught.value)
    update().inc(field, value, limits="ignore").compile(now=NOW)
    update().inc(field, value, limits="check").compile(now=NOW)


@pytest.mark.parametrize("field", [Account.pairs, Account.level, Account.even])
def test_an_increment_does_not_check_other_rules(field: Any) -> None:
    for limits in (None, "check"):
        with pytest.raises(InvalidQueryError, match="every rule"):
            update().inc(field, 1, limits=limits).compile(now=NOW)
    command = update().inc(field, 1, limits="ignore").compile(now=NOW)
    assert command.filter == {"_id": {"$eq": "a"}}


def test_an_increment_away_from_the_limits_compiles_as_before() -> None:
    for field, value in (
        (Account.credit, 5),
        (Account.opens, -1),
        (Account.money, Decimal(1)),
        (Account.price, Decimal(-1)),
        (Account.address.at(Address.visits), 1),
    ):
        command = update().inc(field, value).compile(now=NOW)
        assert "$expr" not in str(command.filter)
    with pytest.raises(InvalidQueryError, match="limits must be"):
        update().inc(Account.balance, 1, limits="other").compile(now=NOW)


async def test_limits_check_leaves_out_what_would_pass_them(db: OdeemContext) -> None:
    async with db:
        await Account.insert_many([Account(id=k, balance=b) for k, b in (("a", 3), ("b", 9))])
        spend = Account.update().where(Account.balance.gte(0))
        spend = spend.inc(Account.balance, -5, limits="check")
        assert (await spend.many()).matched == 1
        assert (await update().inc(Account.balance, -5, limits="check").one()).matched == 0
        assert (
            await update().inc(Account.balance, -4, limits="check").one_and_return("after") is None
        )
        assert (await update().inc(Account.balance, -3, limits="check").one()).matched == 1
        assert (await update().inc(Account.balance, 101, limits="check").one()).matched == 0
        assert (await update().inc(Account.balance, 100, limits="check").one()).matched == 1
        found = await Account.find().sort(Account.id.asc()).to_list()
        assert [a.balance for a in found] == [100, 4]

        # Without the field, or with a value that is not a number, there is no sum to check.
        for change in (
            {"$unset": {"balance": ""}},
            {"$set": {"balance": None}},
            {"$set": {"balance": "3"}},
        ):
            await db.database["accounts"].update_one({"_id": "a"}, change)
            assert (await update().inc(Account.balance, 1, limits="check").one()).matched == 0

        assert (await update("b").inc(Account.balance, -5, limits="ignore").one()).matched == 1
        with pytest.raises(ValidationError):
            await Account.find().where(Account.id.eq("b")).one()


async def test_concurrent_increments_stop_at_the_limit(db: OdeemContext) -> None:
    async with db:
        await Account.insert(Account(id="a", balance=20))
        spend = update().inc(Account.balance, -1, limits="check")
        results = await asyncio.gather(*(spend.one() for _ in range(50)))
        assert sum(r.matched for r in results) == 20
        assert (await stored(db))["balance"] == 0


async def test_limits_check_in_a_transaction(db: OdeemContext) -> None:
    async with db:
        await Account.insert(Account(id="a", balance=3))
        async with transaction():
            assert (await update().inc(Account.balance, -2, limits="check").one()).matched == 1
            assert (await update().inc(Account.balance, -2, limits="check").one()).matched == 0
        assert (await stored(db))["balance"] == 1


class Numbers(Model, collection="numbers"):
    id: Attr[int]
    whole: Attr[Annotated[int, Interval(ge=-3, lt=2**53)]] = default(0)
    real: Attr[Annotated[float, Field(ge=-0.3, le=1.1)]] = default(0.0)
    finite: Attr[Annotated[float, AllowInfNan(False)]] = default(0.0)
    exact: Attr[Annotated[Decimal, Field(gt=Decimal("-0.3"))]] = default(Decimal(0))
    amount: Attr[Decimal] = default(Decimal(0))


WHOLE = [0, 1, -3, 5, 2**31 - 1, 2**53 - 1, 2**63 - 1]
REAL = [0.0, 0.1, 0.2, -0.3, 0.7, 1.1, 1e308, -1e308, math.inf, math.nan]
EXACT = [Decimal(v) for v in ("0", "0.1", "-0.2", "-0.3", "9E+6144", "-9E+6144")]


@pytest.mark.parametrize(
    ("name", "values", "increments"),
    [
        ("whole", WHOLE, WHOLE + [-1, -4, -(2**62)]),
        ("real", REAL, [v for v in REAL if math.isfinite(v)] + [-0.1, -0.2]),
        ("finite", REAL, [v for v in REAL if math.isfinite(v)]),
        ("exact", EXACT, EXACT),
        ("amount", EXACT, EXACT),
    ],
)
async def test_what_matches_can_always_be_read(
    db: OdeemContext, name: str, values: list[Any], increments: list[Any]
) -> None:
    """Every pair of a stored value and an increment, compared with what Pydantic accepts."""
    collection = db.database["numbers"]
    field: Any = getattr(Numbers, name)
    adapter: TypeAdapter[Any] = TypeAdapter(Numbers.model_fields[name].rebuild_annotation())

    def valid(value: Any) -> bool:
        try:
            adapter.validate_python(value.to_decimal() if isinstance(value, Decimal128) else value)
        except ValidationError:
            return False
        return True

    matched = 0
    async with db:
        for case, (value, increment) in enumerate(itertools.product(values, increments)):
            before = Decimal128(value) if isinstance(value, Decimal) else value
            if isinstance(before, int):
                before = Int64(before)
            await collection.insert_many(
                [{"_id": n, name: before} for n in (2 * case, 2 * case + 1)]
            )
            change = Decimal128(increment) if isinstance(increment, Decimal) else increment
            # The same increment, without conditions: what would be stored.
            try:
                await collection.update_one({"_id": 2 * case}, {"$inc": {name: change}})
            except WriteError:  # Over 64 bits.
                expected = False
            else:
                document = await collection.find_one({"_id": 2 * case})
                assert document is not None
                expected = valid(document[name])
            query = Numbers.update().where(Numbers.id.eq(2 * case + 1))
            try:
                result = await query.inc(field, increment, limits="check").one()
            except WriteError:
                assert not expected
                continue
            assert bool(result.matched) == expected, (value, increment)
            matched += result.matched
    assert 0 < matched < len(values) * len(increments)


# ---------------------------------------------------------- inside an embedded model


async def test_an_absent_embedded_model_is_not_created_incomplete(db: OdeemContext) -> None:
    collection = db.database["accounts"]
    move = update().set(Account.address.at(Address.city), "Rome")
    whole = {"c": "Oslo", "street": "x"}
    async with db:
        for value, matched in (
            (whole, 1),
            (None, 0),
            ("text", 0),
            (list[Any](), 0),
            (Ellipsis, 0),
        ):
            document: dict[str, Any] = {"_id": "a", "balance": 1}
            if value is not Ellipsis:
                document["adr"] = value
            await collection.replace_one({"_id": "a"}, document, upsert=True)
            assert (await move.one()).matched == matched
            expected = {**document, "adr": {"c": "Rome", "street": "x"}} if matched else document
            assert await stored(db) == expected

        # MongoDB sees an object in it, and then refuses to write.
        await collection.update_one({"_id": "a"}, {"$set": {"adr": [whole]}})
        with pytest.raises(WriteError):
            await move.one()


async def test_a_complete_embedded_model_can_be_created(db: OdeemContext) -> None:
    async with db:
        await db.database["accounts"].insert_one({"_id": "a", "balance": 1})
        await update().set(Account.preferences.at(Preferences.theme), "dark").one()
        moved = update().set(Account.address.at(Address.city), "Rome")
        await moved.set(Account.address.at(Address.street), "x").one()
        found = await Account.find().one()
        assert found.preferences == Preferences(theme="dark")
        assert found.address == Address(city="Rome", street="x")


def test_conditions_on_embedded_models() -> None:
    inside = Account.profile.at(Profile.home)
    deep = Account.profile.at(Profile.address)
    exists = {"$type": "object"}

    def conditions(query: Any) -> list[Any]:
        sent = query.compile(now=NOW).filter
        found: list[Any] = sent["$and"][1:] if "$and" in sent else []
        return found

    # `home` is required, so only `profile` can be missing.
    assert conditions(update().set(inside.at(Address.city), "x")) == [{"profile": exists}]
    both = update().set(inside.at(Address.city), "x").set(inside.at(Address.street), "y")
    assert conditions(both) == []
    # Both levels can be missing.
    assert conditions(update().set(deep.at(Address.city), "x")) == [
        {"profile": exists},
        {"profile.a": exists},
    ]
    assert conditions(both.set(deep.at(Address.city), "x")) == [{"profile.a": exists}]
    assert conditions(update().unset(deep.at(Address.visits))) == []
    assert conditions(update().set(Account.address, None)) == []


class Event(Model, collection="events"):
    id: Attr[str]
    kind: Attr[Annotated[str, Kind()]]
    place: Attr[Address]
    seats: Attr[Annotated[int, Ge(3)]]


class Concert(Event, kind="concert"):
    seats: Attr[Annotated[int, Ge(3)]] = default(5)


def test_a_subclass_may_not_store_an_inherited_field() -> None:
    query = Event.update().where(Event.id.eq("a"))
    with pytest.raises(InvalidQueryError, match='limits="check"'):
        query.inc(Event.seats, 1).compile(now=NOW)
    query.inc(Event.seats, 3).compile(now=NOW)


# --------------------------------------------------------------------------- save()


class Range(Embedded):
    low: Attr[int]
    high: Attr[int]


def ordered(value: Range) -> Range:
    if value.low > value.high:
        raise ValueError("low is over high")
    return value


class Sensor(Model, collection="sensors"):
    id: Attr[str]
    name: Attr[str] = default("")
    range: Attr[Annotated[Range, AfterValidator(ordered)]]


class Outer(Embedded):
    label: Attr[str] = default("")
    range: Attr[Range]


def labelled(value: Outer) -> Outer:
    ordered(value.range)
    return value


class Nested(Model, collection="sensors"):
    id: Attr[str]
    outer: Attr[Annotated[Outer, AfterValidator(labelled)]]


class Revised(Model, collection="sensors"):
    id: Attr[str]
    range: Attr[Annotated[Range, AfterValidator(ordered)]]
    revision: Attr[Annotated[int, Revision()]] = default(0)


async def test_save_writes_a_validated_embedded_model_whole(db: OdeemContext) -> None:
    async with db:
        await Sensor.insert(Sensor(id="a", range=Range(low=1, high=9)))
        first, second = await Sensor.find().one(), await Sensor.find().one()
        first.range.low = 8
        first.name = "kept"
        second.range.high = 2
        await first.save()
        await second.save()
        found = await Sensor.find().one()
        assert (found.name, found.range) == ("kept", Range(low=1, high=2))
        assert not await second.save()
        second.range.high = 3
        assert await second.save()
        assert (await Sensor.find().one()).range == Range(low=1, high=3)

        await db.database["sensors"].update_one({"_id": "a"}, {"$set": {"range.unit": "C"}})
        found = await Sensor.find().one()
        found.range.low = 2
        with pytest.raises(UnknownFieldsError, match="range.unit"):
            await found.save()


async def test_save_writes_whole_from_the_outermost_validator(db: OdeemContext) -> None:
    async with db:
        await Nested.insert(Nested(id="a", outer=Outer(range=Range(low=1, high=9))))
        first, second = await Nested.find().one(), await Nested.find().one()
        first.outer.range.low = 8
        second.outer.range.high = 2
        await first.save()
        await Nested.save_many([second])
        assert (await Nested.find().one()).outer.range == Range(low=1, high=2)


async def test_save_with_a_revision_still_sends_what_changed(db: OdeemContext) -> None:
    async with db:
        await Revised.insert(Revised(id="a", range=Range(low=1, high=9)))
        await db.database["sensors"].update_one({"_id": "a"}, {"$set": {"range.unit": "C"}})
        first, second = await Revised.find().one(), await Revised.find().one()
        first.range.low = 8
        second.range.high = 2
        await first.save()
        with pytest.raises(RevisionConflictError):
            await second.save()
        document = await db.database["sensors"].find_one({"_id": "a"})
        assert document is not None
        assert document["range"] == {"low": 8, "high": 9, "unit": "C"}
