"""Upserts: compiling without a connection, and what they do on a real MongoDB."""

import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Self

import bson
import pytest
from bson import Decimal128, Int64, ObjectId
from odeem import (
    Attr,
    BsonName,
    Contract,
    CreatedAt,
    Embedded,
    Generated,
    Id,
    Index,
    Internal,
    Kind,
    Model,
    OdeemContext,
    Revision,
    UniqueIndex,
    UpdatedAt,
    declared_indexes,
    default,
    default_factory,
    omitted,
)
from odeem import transaction as in_transaction
from odeem.errors import (
    InvalidModelError,
    InvalidQueryError,
    InvalidValueError,
    NotLoadedError,
    PartialWriteError,
)
from odeem.meta import RESERVED_NAME
from odeem.upsert import Upsert, UpsertManyResult, UpsertResult
from pydantic import Field, ValidationError, model_validator
from pymongo import WriteConcern
from pymongo.collation import Collation
from pymongo.errors import DuplicateKeyError, WriteConcernError, WriteError

NOW = datetime(2026, 1, 2, tzinfo=UTC)


class Address(Embedded):
    city: Attr[Annotated[str, BsonName("c")]]
    street: Attr[str]


class Prefs(Embedded):
    theme: Attr[Annotated[str, BsonName("t")]] = default("light")
    size: Attr[int] = default(1)


class User(Model, collection="users"):
    id: Attr[Annotated[Id, Generated()]]
    email: Attr[Annotated[str, UniqueIndex(), BsonName("e")]]
    name: Attr[str]
    nick: Attr[str | None] = default(None)
    logins: Attr[int] = default(0)
    points: Attr[Annotated[int, Field(ge=0, le=2000)]] = default(0)
    prefs: Attr[Prefs | None] = default(None)
    score: Attr[int | None] = default(None)
    home: Attr[Address | None] = default(None)
    tenant: Attr[Annotated[str, Internal()]] = default("t")
    revision: Attr[Annotated[int, Revision()]] = default(0)
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


class UserCreate(Contract[User]):
    email: str
    name: str
    nick: str | None = None
    logins: int = 0
    points: int = 0
    prefs: Prefs | None = None
    home: Address | None = None


class UserPatch(Contract[User]):
    name: str = omitted()


class Stock(Model, collection="stock"):
    id: Attr[str]
    shop: Attr[str]
    sku: Attr[str]
    units: Attr[int]

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        yield Index(cls.shop.asc(), cls.sku.asc(), unique=True)


HOME = Address(city="Lima", street="s")
CITY = User.home.at(Address.city)


def user(email: str = "a", name: str = "Ada", **values: Any) -> UserCreate:
    return UserCreate(email=email, name=name, **values)


def by_email(email: str = "a") -> Any:
    return User.update().where(User.email.eq(email))


async def create_indexes(db: OdeemContext) -> None:
    await db.database["users"].create_index("e", unique=True)
    await db.database["stock"].create_index(["shop", "sku"], unique=True)


# --------------------------------------------------------------------------- compilation


def test_compile_splits_the_document() -> None:
    command = (
        by_email()
        .set(User.name, "Grace")
        .set(User.prefs.at(Prefs.theme), "dark")
        .inc(User.logins, 2)
        .unset(User.nick)
        .or_insert(user(prefs=Prefs(size=2), nick="x"), tenant="t9")
        .compile(now=NOW)
    )
    assert command.filter == {"e": {"$eq": "a"}}
    inserted = command.update.pop("$setOnInsert")
    assert isinstance(inserted.pop("_id"), ObjectId)
    assert inserted == {
        "e": "a",
        "points": 0,
        "score": None,
        "home": None,
        "prefs.size": 2,
        "tenant": "t9",
        "created_at": NOW,
    }
    assert command.update == {
        "$set": {"name": "Grace", "prefs.t": "dark", "updated_at": NOW},
        "$inc": {"logins": 2, "revision": 1},
        "$unset": {"nick": ""},
    }


def test_compile_without_changes_leaves_the_document_alone() -> None:
    command = by_email().or_insert(user()).compile(now=NOW)
    assert command.update.keys() == {"$setOnInsert"}
    assert command.update["$setOnInsert"]["revision"] == 1


@pytest.mark.parametrize(
    ("upsert", "message"),
    [
        (User.update().or_insert(user()), "needs where"),
        (User.update().where(User.name.eq("Ada")).or_insert(user()), "unique index"),
        (User.update().where(User.email.ne("a")).or_insert(user()), r"only accepts eq\(\)"),
        (User.update().where(User.email.eq("a") | User.email.eq("b")).or_insert(user()), "only"),
        (by_email("b").or_insert(user("a")), "same value"),
        (by_email().set(User.email, "b").or_insert(user()), "identifies"),
        (User.update().where(User.email.eq("a"), User.email.eq("b")).or_insert(user()), "two diff"),
        (by_email().where(User.home.eq(HOME), CITY.eq("Lima")).or_insert(user(home=HOME)), "twice"),
        (by_email().inc(User.score, 1).or_insert(user()), "is null"),
        (by_email().set(CITY, "x").or_insert(user(home=HOME)), "'home' may be missing"),
        (by_email().set(User.prefs.at(Prefs.size), 2).or_insert(user()), "has no 'prefs'"),
        (by_email().inc(User.points, 1).or_insert(user()), 'limits="ignore"'),
        (by_email().inc(User.points, 1, limits="check").or_insert(user()), 'limits="check"'),
        (by_email().sort(User.name.asc()).or_insert(user()), "sort"),
        (
            Stock.update()
            .where(Stock.shop.eq("a"))
            .or_insert(Stock(id="1", shop="a", sku="b", units=0)),
            "unique index",
        ),
    ],
)
def test_compile_refuses(upsert: Upsert[Any], message: str) -> None:
    with pytest.raises(InvalidQueryError, match=message):
        upsert.compile(now=NOW)


def test_messages_do_not_show_values() -> None:
    with pytest.raises(InvalidQueryError) as caught:
        by_email("secret").or_insert(user("hidden")).compile(now=NOW)
    assert "secret" not in str(caught.value) and "hidden" not in str(caught.value)


# --------------------------------------------------------------------------- execution


async def test_inserts_and_then_changes(db: OdeemContext) -> None:
    await create_indexes(db)
    async with db:
        upsert = by_email().set(User.name, "Grace").inc(User.logins, 1).or_insert(user())
        assert await upsert.one() == UpsertResult(inserted=True, modified=False)
        first = await User.find().one()
        assert (first.name, first.logins, first.revision) == ("Grace", 1, 1)
        assert first.created_at == first.updated_at

        await asyncio.sleep(0.002)
        assert await upsert.one() == UpsertResult(inserted=False, modified=True)
        second = await User.find().one()
        assert (second.id, second.logins, second.revision) == (first.id, 2, 2)
        assert second.updated_at > second.created_at == first.created_at


async def test_inserted_document_is_the_same_as_with_insert(db: OdeemContext) -> None:
    await create_indexes(db)
    data = user(home=Address(city="Lima", street="s"), nick="x")
    async with db:
        await by_email().set(User.name, "Ada").or_insert(data).one()
        raw = await db.database["users"].find_one({})
        assert raw is not None
        await User.delete().where(User.email.eq("a")).one()
        await User.insert(data)
        other = await db.database["users"].find_one({})
        assert other is not None
        changing = {"_id", "created_at", "updated_at"}
        assert {k: v for k, v in raw.items() if k not in changing} == {
            k: v for k, v in other.items() if k not in changing
        }


async def test_get_or_create(db: OdeemContext) -> None:
    await create_indexes(db)
    async with db:
        created = await by_email().or_insert(user()).one_and_return("after")
        found = await by_email().or_insert(user(name="Other")).one_and_return("after")
        assert found == created and found.name == "Ada"
        assert await by_email().or_insert(user()).one() == UpsertResult(False, False)

        # What it returns can be saved.
        found.name = "Grace"
        assert await found.save()


async def test_one_and_return_before(db: OdeemContext) -> None:
    await create_indexes(db)
    async with db:
        upsert = by_email().apply(UserPatch(name="Grace")).or_insert(user())
        assert await upsert.one_and_return("before") is None
        before = await by_email().set(User.name, "Z").or_insert(user()).one_and_return("before")
        assert before is not None and before.name == "Grace"


async def test_by_identity_and_compound_key(db: OdeemContext) -> None:
    await create_indexes(db)
    row = Stock(id="1", shop="a", sku="b", units=0)
    async with db:
        await Stock.update().where(Stock.id.eq("1")).set(Stock.units, 5).or_insert(row).one()
        both = Stock.update().where(Stock.shop.eq("a"), Stock.sku.eq("b")).inc(Stock.units, 1)
        # The identity to insert is not used if the document exists.
        entity = await both.or_insert(row.model_copy(update={"id": "2"})).one_and_return("after")
        assert (entity.id, entity.units) == ("1", 6)


async def test_simultaneous_upserts_insert_once(db: OdeemContext) -> None:
    await create_indexes(db)
    # With one more field, the server does not try again by itself.
    query = User.update().where(User.email.eq("a"), User.tenant.eq("t")).inc(User.logins, 1)
    async with db:
        results = await asyncio.gather(*(query.or_insert(user()).one() for _ in range(40)))
        assert sum(r.inserted for r in results) == 1
        assert (await User.find().one()).logins == 40

        many = [by_email(str(i)).inc(User.logins, 1).or_insert(user(str(i))) for i in range(20)]
        totals = await asyncio.gather(*(User.upsert_many(many) for _ in range(8)))
        assert sum(len(t.inserted) for t in totals) == 20
        assert sum(t.matched for t in totals) == 140


async def test_another_document_in_the_way_is_an_error(db: OdeemContext) -> None:
    await create_indexes(db)
    query = User.update().where(User.email.eq("a"), User.tenant.eq("other"))
    async with db:
        await User.insert(user())
        with pytest.raises(DuplicateKeyError):
            await query.or_insert(user(), tenant="other").one()


async def test_transaction_forgets_what_was_aborted(db: OdeemContext) -> None:
    await create_indexes(db)
    entity: User | None = None
    async with db:
        with pytest.raises(ZeroDivisionError):
            async with in_transaction():
                entity = await by_email().or_insert(user()).one_and_return("after")
                raise ZeroDivisionError
        assert entity is not None and await User.find().count() == 0
        entity.name = "x"
        with pytest.raises(NotLoadedError):
            await entity.save()


# --------------------------------------------------------------------------- upsert_many()


async def test_upsert_many(db: OdeemContext) -> None:
    await create_indexes(db)
    async with db:
        await User.insert_many([user("a"), user("b", "Same")])
        rows = [("a", "A"), ("b", "Same"), ("c", "C")]
        upserts = [by_email(e).set(User.name, n).or_insert(user(e, n)) for e, n in rows]
        # `updated_at` and the revision also change in "b".
        assert await User.upsert_many(upserts) == UpsertManyResult((2,), 2, 2)
        stored = await User.find().sort(User.email.asc()).to_list()
        assert [(u.email, u.name, u.revision) for u in stored] == [
            ("a", "A", 2),
            ("b", "Same", 2),
            ("c", "C", 1),
        ]
        assert await User.upsert_many([]) == UpsertManyResult((), 0, 0)


async def test_upsert_many_checks_everything_first(db: OdeemContext) -> None:
    async with db:
        good = by_email("a").or_insert(user("a"))
        with pytest.raises(InvalidQueryError) as caught:
            await User.upsert_many([good, by_email("b").or_insert(user("c"))])
        assert caught.value.__notes__ == ["In upsert 1 of upsert_many(). Nothing was written."]
        with pytest.raises(InvalidQueryError, match="same document"):
            await User.upsert_many([good, good])
        with pytest.raises(InvalidQueryError, match="not an or_insert"):
            await Stock.upsert_many([good])  # type: ignore[list-item]
        with pytest.raises(ValidationError):
            broken = Stock(id="1", shop="a", sku="b", units=0)
            broken.units = "many"  # type: ignore[assignment]
            await Stock.upsert_many([Stock.update().where(Stock.id.eq("1")).or_insert(broken)])
        assert await User.find().count() == 0


async def test_upsert_many_tells_what_was_rejected(db: OdeemContext) -> None:
    await create_indexes(db)
    await db.database["users"].create_index("name", unique=True)
    async with db:
        await User.insert(user("a", "Ada"))
        upserts = [by_email(e).or_insert(user(e, n)) for e, n in (("b", "Ada"), ("c", "C"))]
        with pytest.raises(PartialWriteError) as caught:
            await User.upsert_many(upserts)
        assert type(caught.value.failed[0]) is DuplicateKeyError
        assert caught.value.written == [upserts[1]]
        assert await User.find().count() == 2

        with pytest.raises(PartialWriteError) as caught:
            async with in_transaction():
                await User.upsert_many([by_email("d").or_insert(user("d", "D")), upserts[0]])
        assert list(caught.value.written) == []
        assert await User.find().count() == 2


# --------------------------------------------------------------------------- kinds and unions


class Device(Model, collection="devices"):
    id: Attr[Annotated[Id, Generated()]]
    kind: Attr[Annotated[str, Kind()]]
    serial: Attr[Annotated[str, UniqueIndex()]]
    label: Attr[str] = default("")


class Phone(Device, kind="phone"):
    number: Attr[Annotated[str, UniqueIndex()]]


class Laptop(Device, kind="laptop"):
    ram: Attr[int] = default(0)


class PhoneCreate(Contract[Phone]):
    serial: str
    number: str


async def create_device_indexes(db: OdeemContext) -> None:
    for spec in declared_indexes(Device):
        await db.database["devices"].create_index(spec.keys, name=spec.name, **spec.options)


async def test_model_that_shares_its_collection(db: OdeemContext) -> None:
    await create_device_indexes(db)
    phone = PhoneCreate(serial="s1", number="1")
    query = Phone.update().where(Phone.number.eq("1")).set(Phone.label, "x")
    async with db:
        created = await query.or_insert(phone).one_and_return("after")
        assert type(created) is Phone and created.kind == "phone"
        results = await asyncio.gather(*(query.or_insert(phone).one() for _ in range(10)))
        assert not any(r.inserted for r in results)

        # The base model inserts a concrete one, and reads it as what it is.
        laptop = Laptop(id=Id(), kind="laptop", serial="s2")
        base = Device.update().where(Device.serial.eq("s2")).or_insert(laptop)
        assert type(await base.one_and_return("after")) is Laptop
        with pytest.raises(InvalidQueryError, match="same unique key"):
            await Device.upsert_many([base, query.or_insert(phone)])
        by_serial = Phone.update().where(Phone.serial.eq("s1")).or_insert(phone)
        assert await Device.upsert_many([base, by_serial]) == UpsertManyResult((), 2, 0)

        # A laptop already has that serial: it does not become a phone.
        with pytest.raises(DuplicateKeyError):
            await (
                Phone.update()
                .where(Phone.serial.eq("s2"))
                .or_insert(PhoneCreate(serial="s2", number="2"))
                .one()
            )
        assert await Device.find().count() == 2


class Card(Embedded):
    kind: Attr[Literal["card"]]
    last4: Attr[str]


class Cash(Embedded):
    kind: Attr[Literal["cash"]]
    till: Attr[int]


class Payment(Model, collection="payments"):
    id: Attr[str]
    method: Attr[Annotated[Card | Cash, Field(discriminator="kind")]]


async def test_change_inside_a_union(db: OdeemContext) -> None:
    card = Payment(id="1", method=Card(kind="card", last4="0000"))
    cash = Payment(id="1", method=Cash(kind="cash", till=1))
    change = Payment.update().where(Payment.id.eq("1")).set(Payment.method.at(Card.last4), "1234")
    async with db:
        with pytest.raises(InvalidQueryError, match="another variant"):
            await change.or_insert(cash).one()
        entity = await change.or_insert(card).one_and_return("after")
        assert entity.method == Card(kind="card", last4="1234")

        await cash.replace()
        with pytest.raises(DuplicateKeyError):
            await change.or_insert(card).one()


async def test_document_of_a_kind_that_is_not_known(db: OdeemContext) -> None:
    await create_device_indexes(db)
    laptop = Laptop(id=Id(), kind="laptop", serial="s1")
    stored = {"_id": Id(), "kind": "watch", "serial": "s1"}
    await db.database["devices"].insert_one(stored)
    async with db:
        for query in (Device.update(), Laptop.update()):
            upsert = query.where(Device.serial.eq("s1")).set(Device.label, "x").or_insert(laptop)  # type: ignore[arg-type]
            with pytest.raises(DuplicateKeyError):
                await upsert.one()
    assert await db.database["devices"].find().to_list() == [stored]


async def test_where_with_the_kind_or_the_variant(db: OdeemContext) -> None:
    await create_device_indexes(db)
    laptop = Laptop(id=Id(), kind="laptop", serial="s1")
    card = Payment(id="1", method=Card(kind="card", last4="0000"))
    async with db:
        query = Device.update().where(Device.serial.eq("s1"), Device.kind.eq("laptop"))
        assert (await query.set(Device.label, "x").or_insert(laptop).one()).inserted
        assert (await query.set(Device.label, "y").or_insert(laptop).one()).modified

        chosen = Payment.update().where(Payment.id.eq("1"), Payment.method.at(Card.kind).eq("card"))
        change = chosen.set(Payment.method.at(Card.last4), "1").or_insert(card)
        assert (await change.one()).inserted
        assert not (await change.one()).inserted


# --------------------------------------------------------------------------- counters


class Counter(Model, collection="counters"):
    id: Attr[str]
    name: Attr[Annotated[str | None, UniqueIndex()]] = default(None)
    last: Attr[int]
    total: Attr[Decimal] = default(Decimal(0))
    ratio: Attr[float] = default(0.0)
    label: Attr[str] = default("")
    extra: Attr[dict[str, Any]] = default_factory(dict)
    note: Attr[str | None] = default(None)
    home: Attr[Address]
    revision: Attr[Annotated[int, Revision()]] = default(0)


def counter(last: int = 1000, **values: Any) -> Counter:
    return Counter(id="a", last=last, home=HOME, **values)


def count(**values: Any) -> Any:
    query = Counter.update().where(Counter.id.eq("a")).inc(Counter.last, 1)
    return query.or_insert(counter(**values))


async def test_counter_that_starts_elsewhere(db: OdeemContext) -> None:
    async with db:
        first = await count().one_and_return("after")
        assert (first.last, first.revision) == (1001, 1)
        second = await count().one_and_return("after")
        assert (second.last, second.revision) == (1002, 2)
        assert await count().one() == UpsertResult(inserted=False, modified=True)
        numbers = await asyncio.gather(*(count().one_and_return("after") for _ in range(50)))
        assert sorted(n.last for n in numbers) == list(range(1004, 1054))


async def test_counter_by_another_unique_key(db: OdeemContext) -> None:
    await db.database["counters"].create_index("name", unique=True)
    query = Counter.update().where(Counter.name.eq("n"), Counter.label.eq(""))
    upsert = query.inc(Counter.last, 1).or_insert(counter(name="n"))
    async with db:
        await asyncio.gather(*(upsert.one() for _ in range(40)))
        only = await Counter.find().one()
        assert (only.id, only.last, only.revision) == ("a", 1040, 40)
        assert await Counter.upsert_many([upsert]) == UpsertManyResult((), 1, 1)


async def test_counter_inserts_what_the_changes_leave(db: OdeemContext) -> None:
    texts = {"$add": ["$last", 1], "x": "$last"}
    start = counter(total=Decimal("1.10"), ratio=0.5, label="$last", extra=texts, note="n")
    upsert = (
        Counter.update()
        .where(Counter.id.eq("a"))
        .inc(Counter.last, 1)
        .inc(Counter.total, Decimal("2.2"))
        .inc(Counter.ratio, 0.25)
        .set(Counter.home.at(Address.city), "$label")
        .unset(Counter.note)
        .or_insert(start)
    )
    async with db:
        for turn in (1, 2):
            await upsert.one()
            stored = await db.database["counters"].find_one({})
            assert stored == {
                "_id": "a",
                "name": None,
                "last": 1000 + turn,
                "total": Decimal128(Decimal("1.10") + turn * Decimal("2.2")),
                "ratio": 0.5 + turn * 0.25,
                "label": "$last",
                "extra": texts,
                "home": {"c": "$label", "street": "s"},
                "revision": turn,
            }
        await Counter.update().where(Counter.id.eq("a")).set(Counter.extra, {}).one()
        await count().update.set(Counter.extra, texts).or_insert(start).one()
        assert (await Counter.find().one()).extra == texts


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ({}, {"last": 1}),
        ({"u": 1}, {"u": 1, "last": 1}),
        ({RESERVED_NAME: None, "u": 1}, {RESERVED_NAME: None, "u": 1, "last": 1}),
        ({RESERVED_NAME: 5}, None),
        # The only one that cannot be told apart: no value is lost.
        ({RESERVED_NAME: None}, {"last": 1001}),
    ],
)
async def test_what_the_reserved_field_holds(
    db: OdeemContext, stored: dict[str, Any], expected: dict[str, Any] | None
) -> None:
    counters = db.database["counters"]
    await counters.insert_one({"_id": "a", **stored})
    async with db:
        if expected is None:
            with pytest.raises(DuplicateKeyError):
                await count().one()
            assert await counters.find_one({}) == {"_id": "a", **stored}
            return
        assert not (await count().one()).inserted
    found = await counters.find_one({}) or {}
    assert expected.items() <= found.items() and (RESERVED_NAME in found) == (
        RESERVED_NAME in expected
    )
    assert ("ratio" in found) == (expected["last"] == 1001)


@pytest.mark.parametrize(
    "stored",
    [
        {"last": 1},
        {"last": Int64(2**62)},
        {"last": 2**31 - 1},
        {"last": 1.5},
        {"last": Decimal128("1.50")},
        {"last": None},
        {"last": "x"},
        {"last": NOW.replace(tzinfo=None)},
        {"last": [1]},
        {"last": Int64(2**63 - 1)},
        {"home": None},
        {"home": "x"},
        {"home": {}},
        {"home": {"c": "y", "u": 1}},
        {"home": [{"c": "y"}]},
        {"home": []},
        {"note": {"u": 1}},
        {},
    ],
)
async def test_a_pipeline_changes_a_document_as_the_operators_do(
    db: OdeemContext, stored: dict[str, Any]
) -> None:
    counters = db.database["counters"]
    query = (
        Counter.update()
        .where(Counter.id.eq("a"))
        .inc(Counter.last, 1)
        .set(Counter.home.at(Address.city), "z")
        .unset(Counter.note)
    )
    results: list[Any] = []
    async with db:
        for start in (0, 1000):
            upsert = query.or_insert(counter(start))
            assert isinstance(upsert.compile(now=NOW).update, list) == (start == 1000)
            await counters.replace_one({"_id": "a"}, stored, upsert=True)
            try:
                await upsert.one()
            except WriteError as error:
                assert not isinstance(error, DuplicateKeyError)
                results.append(WriteError)
                found = await counters.find_one({})
                assert found == {"_id": "a", **stored}
                if start:
                    assert "Counter: the stored document does not admit" in str(error)
            else:
                results.append(bson.encode(sort(await counters.find_one({}))))
    assert results[0] == results[1]


def sort(value: Any) -> Any:
    return {k: sort(value[k]) for k in sorted(value)} if isinstance(value, dict) else value


def test_the_document_to_insert_is_checked_with_the_changes() -> None:
    query = by_email().inc(User.points, 1, limits="ignore")
    query.or_insert(user(points=1999)).compile(now=NOW)
    with pytest.raises(InvalidValueError, match="less_than_equal") as caught:
        query.or_insert(user(points=2000)).compile(now=NOW)
    assert "2000" not in str(caught.value) and "2001" not in str(caught.value)
    with pytest.raises(InvalidValueError, match="less_than_equal"):
        by_email().inc(User.points, 2001, limits="ignore").or_insert(user()).compile(now=NOW)
    with pytest.raises(InvalidValueError, match="64 bits"):
        count(last=2**63 - 1).compile(now=NOW)


class Range(Model, collection="ranges"):
    id: Attr[str]
    low: Attr[int]
    high: Attr[int]

    @model_validator(mode="after")
    def ordered(self) -> Self:
        assert self.low <= self.high
        return self


def test_model_validators_run_on_the_document_to_insert() -> None:
    query = Range.update().where(Range.id.eq("a")).without_model_validators()
    data = Range(id="a", low=1, high=2)
    query.set(Range.low, 2).or_insert(data).compile(now=NOW)
    for broken in (query.set(Range.low, 3), query.inc(Range.low, 2)):
        with pytest.raises(InvalidValueError, match="assertion_error"):
            broken.or_insert(data).compile(now=NOW)


def test_the_field_that_an_upsert_reserves() -> None:
    with pytest.raises(InvalidModelError, match="reserves"):

        class Taken(Model):
            id: Attr[str]
            new: Attr[Annotated[str, BsonName(RESERVED_NAME)]]


# --------------------------------------------------------------------------- keys


class Keys(Model, collection="keys"):
    id: Attr[int]
    a: Attr[str]
    b: Attr[str | None]
    tags: Attr[list[str]]

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        yield Index(cls.a.asc(), unique=True, collation=Collation("en", strength=2))
        yield Index(cls.b.asc(), unique=True, sparse=True)
        yield Index(cls.tags.asc(), unique=True)
        yield Index(cls.a.asc(), cls.b.asc(), unique=True, where=cls.a.gt("m"))


def test_indexes_that_do_not_identify_a_document() -> None:
    data = Keys(id=1, a="a", b="b", tags=[])
    for query in (
        Keys.update().where(Keys.a.eq("a"), Keys.b.eq("b")),
        Keys.update().where(Keys.tags.eq([])),
    ):
        with pytest.raises(InvalidQueryError, match="unique index"):
            query.or_insert(data).compile(now=NOW)


async def test_upsert_many_compares_the_key_and_not_the_filter(db: OdeemContext) -> None:
    query = by_email()
    same = query.where(User.tenant.eq("t")).or_insert(user())
    by_id = User(id=Id(), email="b", name="B", created_at=NOW, updated_at=NOW)
    async with db:
        with pytest.raises(InvalidQueryError, match="same document"):
            await User.upsert_many([query.or_insert(user()), same])
        with pytest.raises(InvalidQueryError, match="same unique key"):
            await User.upsert_many(
                [
                    query.or_insert(user()),
                    User.update().where(User.id.eq(by_id.id)).or_insert(by_id),
                ]
            )
        assert await User.find().count() == 0


async def test_the_same_alone_and_together(db: OdeemContext) -> None:
    await create_indexes(db)
    counters = db.database["counters"]
    async with db:
        found = []
        for together in (False, True):
            await counters.delete_many({})
            for _ in range(2):
                await (Counter.upsert_many([count()]) if together else count().one())
            found.append(await counters.find_one({}))
            await counters.update_one({}, {"$set": {"last": None}})
            with pytest.raises((WriteError, PartialWriteError)) as caught:
                await (Counter.upsert_many([count()]) if together else count().one())
            if isinstance(caught.value, PartialWriteError):
                assert type(caught.value.failed[0]) is WriteError
        assert found[0] == found[1]


# --------------------------------------------------------------------------- failures


async def test_get_or_create_changes_nothing(db: OdeemContext) -> None:
    await create_indexes(db)
    async with db:
        await User.insert(user(points=2000))
        before = await db.database["users"].find_one({})
        assert await by_email().or_insert(user(home=HOME)).one() == UpsertResult(False, False)
        assert await db.database["users"].find_one({}) == before


async def test_limits_of_a_document_that_exists(db: OdeemContext) -> None:
    await create_indexes(db)
    query = by_email()
    async with db:
        await User.insert(user(points=2000))
        # Towards the limit it is an error, alone and together, and nothing is sent.
        for change in (query.inc(User.points, 1), query.inc(User.points, 1, limits="check")):
            with pytest.raises(InvalidQueryError, match="limits="):
                await change.or_insert(user()).one()
            with pytest.raises(InvalidQueryError, match="limits="):
                await User.upsert_many([change.or_insert(user())])
        assert (await User.find().one()).revision == 1

        # What the error says to do instead: create, and then check.
        await query.or_insert(user()).one()
        found = await query.inc(User.points, 1, limits="check").one()
        assert (found.matched, (await User.find().one()).points) == (0, 2000)

        # Its missing embedded model is neither half written nor taken as a missing document.
        with pytest.raises(InvalidQueryError, match="assign it whole"):
            await query.set(CITY, "x").or_insert(user(home=HOME)).one()
        whole = await query.set(User.home, HOME).or_insert(user()).one_and_return("after")
        assert whole.home == HOME


async def test_a_document_that_cannot_be_read_was_changed(db: OdeemContext) -> None:
    await db.database["counters"].insert_one({"_id": "a", "last": 1, "ratio": "x"})
    async with db:
        with pytest.raises(ValidationError) as caught:
            await count().one_and_return("after")
        assert "do not repeat it" in caught.value.__notes__[0]
        found = await db.database["counters"].find_one({})
        assert found is not None and found["last"] == 2


async def test_a_duplicate_aborts_the_transaction(db: OdeemContext) -> None:
    await create_indexes(db)
    query = User.update().where(User.email.eq("a"), User.tenant.eq("other"))
    async with db:
        await User.insert(user())
        with pytest.raises(DuplicateKeyError):
            async with in_transaction():
                await query.or_insert(user(), tenant="other").one()
        assert await User.find().count() == 1


async def test_upsert_many_without_the_write_concern(db: OdeemContext) -> None:
    await create_indexes(db)
    await db.database["users"].create_index("name", unique=True)
    concern = WriteConcern(w=3, wtimeout=100)
    weak = OdeemContext(db.database.with_options(write_concern=concern))
    async with weak:
        with pytest.raises(WriteConcernError):
            await User.upsert_many([by_email().or_insert(user())])
        upserts = [by_email(e).or_insert(user(e, n)) for e, n in (("b", "Ada"), ("c", "C"))]
        with pytest.raises(PartialWriteError) as caught:
            await User.upsert_many(upserts)
        assert caught.value.written == [upserts[1]]
        assert type(caught.value.__cause__) is WriteConcernError
