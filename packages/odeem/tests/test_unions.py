"""Discriminated unions of embedded models (docs/design-docs/discriminated-unions.md)."""

import asyncio
import json
from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Any, Literal

import pytest
from bson import Decimal128, Int64, ObjectId
from odeem import (
    Attr,
    BsonName,
    Contract,
    Embedded,
    Generated,
    Id,
    Index,
    Internal,
    Model,
    OdeemContext,
    UniqueIndex,
    declared_indexes,
    default,
    default_factory,
    metadata,
    omitted,
    save_command,
)
from odeem.codec import decode
from odeem.errors import (
    ConflictingUpdateError,
    InvalidContractError,
    InvalidIndexError,
    InvalidModelError,
    InvalidQueryError,
    InvalidValueError,
    StaleDocumentError,
    UnknownFieldsError,
)
from odeem.meta import exactly
from pydantic import (
    AfterValidator,
    Field,
    PydanticUserError,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pymongo.errors import WriteError

NOW = datetime(2026, 1, 2, tzinfo=UTC)


class Brand(Enum):
    VISA = "visa"


class ByEnum(Embedded):
    kind: Attr[Annotated[Literal[Brand.VISA], BsonName("k")]]


class Holder(Embedded):
    name: Attr[Annotated[str, BsonName("n")]]


class Card(Embedded):
    kind: Attr[Annotated[Literal["visa", "amex"], BsonName("k")]]
    last4: Attr[Annotated[str, BsonName("l"), Field(max_length=4)]]
    holder: Attr[Holder | None] = default(None)
    note: Attr[Annotated[str, Internal()]] = default("")
    amount: Attr[int] = default(0)


class Transfer(Embedded):
    kind: Attr[Annotated[Literal["transfer"], BsonName("k")]] = default("transfer")
    iban: Attr[str]
    note: Attr[str] = default("")
    amount: Attr[int] = default(0)


type Method = Annotated[Card | Transfer, Field(discriminator="kind")]


class Order(Model, collection="orders"):
    id: Attr[Annotated[Id, Generated()]]
    payment: Attr[Annotated[Method, BsonName("p")]]
    refund: Attr[Method | None] = default(None)
    tries: Attr[list[Method]] = default_factory(list[Method])


class CardOut(Contract[Card]):
    kind: Literal["visa", "amex"]
    last4: str
    holder: Holder | None


class TransferOut(Contract[Transfer]):
    kind: Literal["transfer"]
    iban: str
    note: str


type MethodOut = Annotated[CardOut | TransferOut, Field(discriminator="kind")]


class OrderOut(Contract[Order]):
    payment: MethodOut
    refund: MethodOut | None
    tries: list[MethodOut]


def card(**values: Any) -> Card:
    return Card.model_validate({"kind": "visa", "last4": "4242", **values})


def order(**values: Any) -> Order:
    return Order.model_validate({"id": ObjectId(), "payment": card(), **values})


# --------------------------------------------------------------- declaration and metadata


def test_metadata_describes_the_variants() -> None:
    for name in ("payment", "refund", "tries"):
        field = metadata(Order)[name]
        assert field.embedded is None
        assert field.embedded_models == (Card, Transfer)
        assert field.variants is not None
        assert field.variants.discriminator == "kind"
        assert field.variants.bson_name == "k"
        assert dict(field.variants.models) == {"visa": Card, "amex": Card, "transfer": Transfer}
    described = json.loads(json.dumps(metadata(Order).describe()))["fields"]
    assert described[1]["variants"]["models"][2] == {"value": "transfer", "model": "Transfer"}
    assert described[0]["variants"] is None


def _define(tp: Any) -> None:
    type("Bad", (Embedded,), {"__annotations__": {"field": Attr[tp]}, "__module__": __name__})


class NoKind(Embedded):
    other: Attr[str]


class Text(Embedded):
    kind: Attr[str]


class Renamed(Embedded):
    kind: Attr[Literal["renamed"]]


@pytest.mark.parametrize(
    ("tp", "message"),
    [
        (Card | Transfer, "needs the name of one field"),
        (list[Card | Transfer], "needs the name of one field"),
        (Annotated[Transfer | ByEnum, Field(discriminator="kind")], "Literal of str or int"),
        (Annotated[Card | Renamed, Field(discriminator="kind")], "same BSON name"),
        (Annotated[Method | list[Holder], Field()], "combination"),
    ],
)
def test_ambiguous_unions_fail_at_definition(tp: Any, message: str) -> None:
    with pytest.raises(InvalidModelError, match=message):
        _define(tp)


@pytest.mark.parametrize("model", [NoKind, Text])
def test_a_variant_without_a_literal_fails_at_definition(model: Any) -> None:
    # Pydantic detects it before Odeem.
    with pytest.raises((TypeError, PydanticUserError, InvalidModelError)):
        _define(Annotated[Card | model, Field(discriminator="kind")])


def test_recursive_union() -> None:
    class Leaf(Embedded):
        kind: Attr[Literal["leaf"]] = default("leaf")
        value: Attr[int]

    class Group(Embedded):
        kind: Attr[Literal["group"]] = default("group")
        items: Attr[list[Annotated[Leaf | Group, Field(discriminator="kind")]]]

    Group.model_rebuild()
    assert metadata(Group)["items"].embedded_models == (Leaf, Group)


# ---------------------------------------------------------------- consultas


def test_paths_use_the_names_of_the_chosen_variant() -> None:
    find = Order.find().where(Order.payment.at(Card.last4).eq("4242"))
    assert find.compile().filter == {"p.l": {"$eq": "4242"}}
    find = Order.find().where(Order.tries.at(Card.holder).at(Holder.name).eq("Ada"))
    assert find.compile().filter == {"tries.holder.n": {"$eq": "Ada"}}
    find = Order.find().where(Order.tries.at(Card.holder.at(Holder.name)).eq("Ada"))
    assert find.compile().filter == {"tries.holder.n": {"$eq": "Ada"}}
    find = Order.find().where(Order.refund.at(Card.kind).eq("visa"))
    assert find.compile().filter == {"refund.k": {"$eq": "visa"}}
    find = Order.find().where(Order.payment.eq(Transfer(iban="ES1")))
    assert find.compile().filter["p"]["$eq"]["k"] == "transfer"
    with pytest.raises(InvalidValueError):
        Order.find().where(Order.payment.at(Card.last4).eq(1)).compile()  # type: ignore[arg-type]
    with pytest.raises(InvalidQueryError, match="does not contain"):
        Order.payment.at(Holder.name)  # type: ignore[arg-type]


def test_text_paths_must_mean_the_same_in_every_variant() -> None:
    meta = metadata(Order)
    assert meta.resolve("payment.last4")[1] == "p.l"
    assert meta.resolve("payment.amount")[1] == "p.amount"
    with pytest.raises(InvalidQueryError, match="not the same in every variant"):
        meta.resolve("payment.note")  # internal only in Card
    with pytest.raises(InvalidQueryError, match="has no field"):
        meta.resolve("payment.nope")


def test_a_path_shared_by_variants_with_the_same_limits() -> None:
    class Cash(Embedded):
        kind: Attr[Literal["cash"]] = default("cash")
        paid: Attr[Annotated[int, Field(ge=0, description="In coins")]]
        code: Attr[Annotated[str, Field(pattern="a")]]

    class Check(Embedded):
        kind: Attr[Literal["check"]] = default("check")
        paid: Attr[Annotated[int, Field(ge=0)]]
        code: Attr[Annotated[str, Field(pattern="b")]]

    class Bill(Model):
        id: Attr[int]
        payment: Attr[Annotated[Cash | Check, Field(discriminator="kind")]]

    assert metadata(Bill).resolve("payment.paid")[1] == "payment.paid"
    with pytest.raises(InvalidQueryError, match="not the same in every variant"):
        metadata(Bill).resolve("payment.code")


def test_page_does_not_sort_inside_a_union() -> None:
    with pytest.raises(InvalidQueryError, match="inside a union"):
        Order.find().sort(Order.payment.at(Card.amount).asc()).compile_page(10)


# ---------------------------------------------------------------- escrituras


def test_update_only_reaches_the_variant_it_writes_to() -> None:
    update = Order.update().where(Order.refund.eq(None))
    command = update.set(Order.payment.at(Card.last4), "1").compile(now=NOW)
    assert command.filter == {
        "$and": [{"refund": {"$eq": None}}, {"p.k": exactly({"$in": ["visa", "amex"]})}]
    }
    assert command.update == {"$set": {"p.l": "1"}}
    command = update.set(Order.payment.at(Transfer.iban), "x").compile(now=NOW)
    assert command.filter["$and"][1] == {"p.k": exactly({"$eq": "transfer"})}
    with pytest.raises(ConflictingUpdateError, match="different variants"):
        update.set(Order.payment.at(Card.last4), "1").set(
            Order.payment.at(Transfer.iban), "x"
        ).compile(now=NOW)
    with pytest.raises(InvalidQueryError, match="tells the variants apart"):
        update.unset(Order.payment.at(Transfer.kind)).compile(now=NOW)


def test_update_of_a_union_inside_an_embedded_model() -> None:
    class Checkout(Embedded):
        method: Attr[Annotated[Method, BsonName("m")]]

    class Basket(Model):
        id: Attr[str]
        checkout: Attr[Annotated[Checkout, BsonName("c")]]

    iban = Basket.checkout.at(Checkout.method).at(Transfer.iban)
    command = Basket.update().where(Basket.id.eq("a")).set(iban, "x").compile(now=NOW)
    assert command.filter["$and"][1] == {"c.m.k": exactly({"$eq": "transfer"})}
    assert command.update == {"$set": {"c.m.iban": "x"}}


def test_update_of_the_whole_union_is_validated() -> None:
    update = Order.update().where(Order.refund.eq(None))
    command = update.set(Order.payment, Transfer(iban="x")).compile(now=NOW)
    assert command.filter == {"refund": {"$eq": None}}
    assert command.update["$set"]["p"]["iban"] == "x"
    with pytest.raises(InvalidValueError):
        update.set(Order.payment, Holder(name="x")).compile(now=NOW)  # type: ignore[arg-type]


def test_update_checks_the_validators_of_the_variant() -> None:
    class Range(Embedded):
        kind: Attr[Literal["range"]] = default("range")
        low: Attr[int]

        @model_validator(mode="after")
        def check(self) -> Range:
            return self

    class Exact(Embedded):
        kind: Attr[Literal["exact"]] = default("exact")
        value: Attr[int]

    class Rule(Model):
        id: Attr[str]
        limit: Attr[Annotated[Range | Exact, Field(discriminator="kind")]]

    update = Rule.update().where(Rule.id.eq("a"))
    update.set(Rule.limit.at(Exact.value), 1).compile(now=NOW)
    with pytest.raises(InvalidQueryError, match="cannot check"):
        update.set(Rule.limit.at(Range.low), 1).compile(now=NOW)


def test_update_does_not_skip_what_validates_the_whole_value() -> None:
    def check(value: Any) -> Any:
        return value

    class Checked(Model):
        id: Attr[str]
        union: Attr[Annotated[Method, AfterValidator(check)]]
        variant: Attr[
            Annotated[
                Annotated[Card, AfterValidator(check)] | Transfer, Field(discriminator="kind")
            ]
        ]
        one: Attr[Annotated[Holder, AfterValidator(check)] | None]
        described: Attr[Annotated[Holder, Field(description="The owner")]]

    update = Checked.update().where(Checked.id.eq("a"))
    for field in (Checked.union, Checked.variant):
        with pytest.raises(InvalidQueryError, match="does not run the validators"):
            update.set(field.at(Card.last4), "1").compile(now=NOW)
    with pytest.raises(InvalidQueryError, match="validators of 'one'; assign the whole field"):
        update.set(Checked.one.at(Holder.name), "x").compile(now=NOW)
    # Assigning the whole value runs them.
    update.set(Checked.union, card()).set(Checked.one, Holder(name="x")).compile(now=NOW)
    update.set(Checked.described.at(Holder.name), "x").compile(now=NOW)


def test_update_does_not_write_inside_items() -> None:
    # MongoDB rejects $set there, and ignores $unset without a word.
    update = Order.update().where(Order.refund.eq(None))
    for change in (
        update.set(Order.tries.at(Transfer.iban), "x"),
        update.inc(Order.tries.at(Transfer.amount), 1),
        update.unset(Order.tries.at(Transfer.note)),
    ):
        with pytest.raises(InvalidQueryError, match="inside the items of 'tries'"):
            change.compile(now=NOW)


def test_unique_index_inside_a_union_is_rejected() -> None:
    class A(Embedded):
        kind: Attr[Literal["a"]] = default("a")
        code: Attr[Annotated[str, UniqueIndex()]]

    class B(Embedded):
        kind: Attr[Literal["b"]] = default("b")

    class Holds(Model):
        id: Attr[str]
        item: Attr[Annotated[A | B, Field(discriminator="kind")]]

    with pytest.raises(InvalidIndexError, match="inside a union"):
        declared_indexes(Holds)


def test_partial_index_over_a_variant() -> None:
    class Indexed(Order, collection="indexed"):
        @classmethod
        def indexes(cls) -> list[Index]:
            iban = Order.payment.at(Transfer.iban)
            kind = Order.payment.at(Transfer.kind)
            return [Index(iban.asc(), unique=True, where=kind.eq("transfer"))]

    (spec,) = declared_indexes(Indexed)
    assert spec.keys == (("p.iban", 1),)
    assert spec.options["partialFilterExpression"] == {"p.k": {"$eq": "transfer"}}


# ---------------------------------------------------------------- contratos


def test_contracts_over_a_union() -> None:
    class Whole(Contract[Order], internal=True):
        payment: Method = omitted()

    assert isinstance(
        Whole.model_validate({"payment": {"kind": "visa", "last4": "1"}}).payment, Card
    )
    assert TypeAdapter(OrderOut).json_schema()["properties"]["payment"]["discriminator"]

    with pytest.raises(InvalidContractError, match="internal fields"):

        class Leak(Contract[Order]):
            payment: Method

    with pytest.raises(InvalidContractError, match="needs the discriminator"):

        class Ambiguous(Contract[Order]):
            tries: list[CardOut | TransferOut]

    with pytest.raises(InvalidContractError, match="type does not match"):

        class Partial(Contract[Order]):
            payment: CardOut


# ---------------------------------------------------------------- MongoDB


async def test_round_trip(db: OdeemContext) -> None:
    async with db:
        original = order(
            refund={"kind": "transfer", "iban": "ES1"},
            tries=[card(kind="amex", holder={"name": "Ada"}), {"kind": "transfer", "iban": "ES2"}],
        )
        saved = await Order.insert(original)
        assert saved == original
        raw = await db.database["orders"].find_one({})
        assert raw is not None
        assert raw["p"]["k"] == "visa"
        assert raw["tries"][0]["holder"] == {"n": "Ada"}
        assert (await Order.find().one()) == original
        found = Order.find().where(Order.tries.at(Transfer.iban).eq("ES2"))
        assert await found.count() == 1


async def test_unknown_variant_fails_when_read(db: OdeemContext) -> None:
    async with db:
        for kind in ("crypto", ["visa"], None, True):
            await db.database["orders"].replace_one({"_id": 1}, {"p": {"k": kind}}, upsert=True)
            with pytest.raises(ValidationError):
                await Order.find().one()


async def test_projection_keeps_each_contract_apart(db: OdeemContext) -> None:
    async with db:
        await Order.insert(
            order(
                payment=card(note="secreto"),
                tries=[card(note="secreto"), Transfer(iban="ES1", note="visible")],
            )
        )
        found = await Order.find().select(OrderOut).one()
        assert isinstance(found.payment, CardOut)
        assert found.payment.holder is None
        assert found.refund is None
        assert isinstance(found.tries[0], CardOut)
        assert isinstance(found.tries[1], TransferOut)
        assert found.tries[1].note == "visible"
        assert "secreto" not in found.model_dump_json()


async def test_save_writes_field_by_field_within_a_variant(db: OdeemContext) -> None:
    async with db:
        saved = await Order.insert(order(payment=card(holder={"name": "Ada"})))
        other = await Order.find().one()
        assert isinstance(saved.payment, Card)
        assert isinstance(other.payment, Card)
        saved.payment.last4 = "1111"
        command = save_command(saved, now=NOW)
        assert command is not None
        assert command.update == {"$set": {"p.l": "1111"}}
        assert command.filter["p.k"] == exactly({"$in": ["visa", "amex"]})
        await saved.save()
        other.payment.kind = "amex"
        assert other.payment.holder
        other.payment.holder.name = "Grace"
        await other.save()
        now = await Order.find().one()
        assert now.payment == card(kind="amex", last4="1111", holder={"name": "Grace"})


async def test_save_replaces_another_variant_whole(db: OdeemContext) -> None:
    async with db:
        saved = await Order.insert(order())
        stale = await Order.find().one()
        saved.payment = Transfer(iban="ES1")
        await saved.save()
        assert (await Order.find().one()).payment == Transfer(iban="ES1")
        # Writing `last4` now would leave a Card field inside Transfer.
        assert isinstance(stale.payment, Card)
        stale.payment.last4 = "1111"
        with pytest.raises(StaleDocumentError):
            await stale.save()

        await db.database["orders"].update_one({}, {"$set": {"p.extra": 1}})
        saved = await Order.find().one()
        saved.payment = card()
        with pytest.raises(UnknownFieldsError, match=r"p\.extra"):
            await saved.save()


async def test_update_does_not_touch_other_variants(db: OdeemContext) -> None:
    async with db:
        await Order.insert(order())
        await Order.insert(order(payment=Transfer(iban="ES1")))
        everything = Order.update().where(Order.refund.eq(None))
        assert (await everything.set(Order.payment.at(Card.last4), "1").many()).matched == 1
        assert (await everything.inc(Order.payment.at(Transfer.amount), 5).many()).matched == 1
        payments = [o.payment for o in await Order.find().to_list()]
        assert payments == [card(last4="1"), Transfer(iban="ES1", amount=5)]


class Metres(Embedded):
    unit: Attr[Annotated[Literal["m"], BsonName("u")]] = default("m")
    size: Attr[Annotated[int, BsonName("s")]]


class Named(Embedded):
    unit: Attr[Annotated[Literal["name"], BsonName("u")]] = default("name")
    size: Attr[Annotated[str, BsonName("s")]]
    inner: Attr[Annotated[Metres | Named, Field(discriminator="unit")] | None] = default(None)


Named.model_rebuild()

type Measure = Annotated[Metres | Named, Field(discriminator="unit")]


class Box(Model, collection="boxes"):
    id: Attr[int]
    size: Attr[Measure]
    sides: Attr[list[Measure]] = default_factory(list[Measure])


async def ids(*where: Any) -> list[int]:
    return [b.id for b in await Box.find().where(*where).sort(Box.id.asc()).to_list()]


async def test_a_query_is_a_path_and_not_a_variant(db: OdeemContext) -> None:
    """The same path holds an int in one variant and a str in the other."""
    async with db:
        await Box.insert_many(
            [
                Box(id=1, size=Metres(size=5), sides=[Metres(size=1), Metres(size=9)]),
                Box(id=2, size=Named(size="5"), sides=[Metres(size=5), Named(size="5")]),
            ]
        )
        assert await ids(Box.size.at(Metres.size).eq(5)) == [1]
        assert await ids(Box.size.at(Named.size).eq("5")) == [2]
        # `ne` is not about metres only: the other variant is different too.
        assert await ids(Box.size.at(Metres.size).ne(5)) == [2]
        assert await ids(Box.size.at(Metres.unit).eq("m"), Box.size.at(Metres.size).ne(5)) == []

        # In a list, each condition may be met by a different item: no side is between 2 and 4.
        side = Box.sides.at(Metres.size)
        assert await ids(side.gt(2), side.lt(4)) == [1]


async def test_recursive_and_optional_unions(db: OdeemContext) -> None:
    async with db:
        deep = Named(size="a", inner=Named(size="b", inner=Metres(size=1)))
        saved = await Box.insert(Box(id=1, size=deep, sides=[deep, Metres(size=2)]))
        assert await Box.find().one() == saved
        assert await ids(Box.size.at(Named.inner).at(Named.inner).at(Metres.size).eq(1)) == [1]

        inner = Box.size.at(Named.inner)
        update = Box.update().where(Box.id.eq(1))
        assert (await update.set(inner.at(Metres.size), 7).one()).matched == 0
        assert (await update.set(inner.at(Named.size), "c").one()).matched == 1
        found = await Box.find().one()
        assert isinstance(found.size, Named)
        assert isinstance(found.size.inner, Named)
        assert found.size.inner.size == "c"

        # One step deeper than the variant that changed: the guard covers the whole path.
        assert isinstance(found.size.inner.inner, Metres)
        found.size.inner.inner.size = 8
        await update.set(inner, Metres(size=3)).one()
        with pytest.raises(StaleDocumentError):
            await found.save()
        found = await Box.find().one()
        assert isinstance(found.size, Named)
        assert found.size.inner == Metres(size=3)


async def test_unknown_fields_of_a_variant_survive_partial_writes(db: OdeemContext) -> None:
    async with db:
        await Order.insert(order())
        await db.database["orders"].update_one({}, {"$set": {"p.extra": {"by": "v2"}}})
        saved = await Order.find().one()
        assert isinstance(saved.payment, Card)
        saved.payment.amount = 3
        await saved.save()
        await (
            Order.update().where(Order.id.eq(saved.id)).inc(Order.payment.at(Card.amount), 1).one()
        )
        raw = await db.database["orders"].find_one({})
        assert raw is not None
        assert (raw["p"]["extra"], raw["p"]["amount"]) == ({"by": "v2"}, 4)


async def test_an_update_races_with_a_change_of_variant(db: OdeemContext) -> None:
    async with db:
        await Order.insert(order())
        for payment in (card(last4="9"), Transfer(iban="ES1")) * 5:
            entity = await Order.find().one()
            entity.payment = payment
            change = Order.update().where(Order.id.eq(entity.id))
            await asyncio.gather(
                entity.save(),
                change.set(Order.payment.at(Card.last4), "1").one(),
                change.set(Order.payment.at(Transfer.iban), "ES2").one(),
            )
            # It would fail if a field of one variant were inside the other.
            assert type((await Order.find().one()).payment) is type(payment)


async def test_projection_of_an_unknown_variant_fails(db: OdeemContext) -> None:
    async with db:
        await Order.insert(order())
        for change in ({"$set": {"p.k": "crypto"}}, {"$unset": {"p.k": ""}}):
            await db.database["orders"].update_one({}, change)
            with pytest.raises(ValidationError):
                await Order.find().select(OrderOut).one()


class Small(Embedded):
    size: Attr[Literal[1]] = default(1)
    note: Attr[str] = default("")


class Large(Embedded):
    size: Attr[Literal[2]] = default(2)


type Sized = Annotated[Small | Large, Field(discriminator="size")]


class Wrapped(Embedded):
    content: Attr[Sized]


class Parcel(Model, collection="parcels"):
    id: Attr[int]
    content: Attr[Sized]
    more: Attr[list[Sized]] = default_factory(list[Sized])
    inside: Attr[Wrapped | None] = default(None)


async def test_a_numeric_discriminator_is_what_mongodb_says(db: OdeemContext) -> None:
    """Reading, querying and writing agree on which variant a document is."""
    async with db:
        note = Parcel.content.at(Small.note)
        small = Parcel.find().where(Parcel.content.at(Small.size).eq(1))
        for stored, readable in (
            (1, True),
            (Int64(1), True),
            (1.0, True),
            (Decimal128("1"), True),
            (True, False),
            (1.5, False),
            (float("nan"), False),
            (Decimal128("Infinity"), False),
            ("1", False),
            (None, False),
        ):
            content = {"size": stored, "note": "a"}
            document: dict[str, Any] = {"content": content}
            await db.database["parcels"].replace_one({"_id": 1}, document, upsert=True)
            assert await small.count() == readable
            change = Parcel.update().where(Parcel.id.eq(1)).set(note, "b")
            assert (await change.one()).matched == readable
            if readable:
                (parcel,) = await Parcel.find().to_list()
                assert parcel == await Parcel.find().one()
                assert parcel.content == Small(note="b")
                parcel.content = Small(note="c")
                assert await parcel.save()
            else:
                with pytest.raises(ValidationError):
                    await Parcel.find().to_list()
                with pytest.raises(ValidationError):
                    await Parcel.find().one()
                for other in ({"more": [{"size": 1}, content]}, {"inside": {"content": content}}):
                    document = {"content": {"size": 1}, **other}
                    await db.database["parcels"].replace_one({"_id": 1}, document)
                    with pytest.raises(ValidationError):
                        await Parcel.find().to_list()


@pytest.mark.parametrize(
    "tp", [list[list[Method]], dict[str, Method], list[dict[str, Card]], list[list[Card]] | None]
)
def test_paths_do_not_reach_everything(tp: Any) -> None:
    """MongoDB would look for a key with the name of the field, and find nothing."""
    model: Any = type(
        "Holds",
        (Model,),
        {"__annotations__": {"id": Attr[str], "v": Attr[tp]}, "__module__": __name__},
    )
    with pytest.raises(InvalidQueryError, match="a path cannot reach the documents inside 'v'"):
        model.v.at(Card.last4)
    with pytest.raises(InvalidQueryError, match="a path cannot reach the documents inside 'v'"):
        metadata(model).resolve("v.last4")


async def test_mongodb_and_writes_inside_items(db: OdeemContext) -> None:
    """Why `update()` rejects them, on every supported version."""
    async with db:
        await Order.insert(order(tries=[card(note="x"), Transfer(iban="ES1", note="y")]))
        raw = db.database["orders"]
        before = await raw.find_one({})
        with pytest.raises(WriteError):
            await raw.update_one({}, {"$set": {"tries.note": "z"}})
        result = await raw.update_one({}, {"$unset": {"tries.note": ""}})
        assert (result.matched_count, result.modified_count) == (1, 0)
        assert await raw.find_one({}) == before


@pytest.mark.parametrize("stored", [["visa"], ["visa", "transfer"], [], {"visa": 1}])
async def test_a_discriminator_inside_an_array_is_of_no_variant(
    db: OdeemContext, stored: Any
) -> None:
    """MongoDB would find it with `$eq`, and the document could not be read afterwards."""
    async with db:
        saved = await Order.insert(order())
        raw = db.database["orders"]
        path = f"{metadata(Order)['payment'].bson_name}.{metadata(Card)['kind'].bson_name}"
        await raw.update_one({}, {"$set": {path: stored}})
        before = await raw.find_one({})
        change = Order.update().where(Order.id.eq(saved.id))
        note = Order.payment.at(Card.note)
        assert (await change.set(note, "z").one()).matched == 0
        assert (await change.unset(note).one()).matched == 0
        assert await raw.find_one({}) == before
        for read in (Order.find().to_list, Order.find().one):
            with pytest.raises(ValidationError):
                await read()


class Zero(Embedded):
    size: Attr[Literal[0]] = default(0)


class One(Embedded):
    size: Attr[Literal[1]] = default(1)


class Crate(Model, collection="crates"):
    id: Attr[int]
    content: Attr[Annotated[Zero | One, Field(discriminator="size")]]


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (Decimal128("-0"), Zero),
        (Decimal128("0E+3"), Zero),
        (-0.0, Zero),
        (Decimal128("1.000"), One),
        (Int64(1), One),
        (Decimal128("0.5"), None),
        (Decimal128("NaN"), None),
        (Decimal128("-Infinity"), None),
        (float("inf"), None),
        (False, None),
        ([1], None),
    ],
)
async def test_numbers_are_compared_as_in_mongodb(
    db: OdeemContext, stored: Any, expected: type[Embedded] | None
) -> None:
    document = {"_id": 1, "content": {"size": stored}}
    async with db:
        await db.database["crates"].insert_one(document)

        async def decoded() -> Crate:
            return Crate.model_validate(decode(Crate, document))

        async def listed() -> Crate:
            return (await Crate.find().to_list())[0]

        # Both ways of decoding: the lazy one passes on what is stored, and falls back to the other.
        for read in (decoded, listed, Crate.find().one):
            if expected is None:
                with pytest.raises(ValidationError):
                    await read()
            else:
                assert type((await read()).content) is expected
        variants = metadata(Crate)["content"].variants
        assert variants is not None
        for model in (Zero, One):
            found = {"content.size": variants.condition((model,))}
            count = await db.database["crates"].count_documents(found)
            assert count == (model is expected)


@pytest.mark.parametrize(
    ("tp", "reached"),
    [
        (Card | list[Card], True),
        (Card | list[str], True),
        (dict[str, int] | Card, True),
        (tuple[Card, str], True),
        (tuple[Card, ...], True),
        (Card | dict[str, Card], False),
        (list[Card] | list[list[Card]], False),
        (list[Card | dict[str, Card]], False),
        (tuple[Card, dict[str, Card]], False),
    ],
)
def test_a_path_finds_every_document_or_is_rejected(tp: Any, reached: bool) -> None:
    model: Any = type(
        "Mixed",
        (Model,),
        {"__annotations__": {"id": Attr[str], "v": Attr[tp]}, "__module__": __name__},
    )
    if reached:
        assert model.v.at(Card.last4).path == ("v", "last4")
    else:
        with pytest.raises(InvalidQueryError, match="a path cannot reach"):
            model.v.at(Card.last4)
