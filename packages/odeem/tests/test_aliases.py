"""`Field(alias=...)` is for data from outside: MongoDB stores the name of the field."""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

import bson
import pytest
from bson.raw_bson import RawBSONDocument
from odeem import (
    Attr,
    BsonName,
    Contract,
    Embedded,
    Group,
    Model,
    OdeemContext,
    Revision,
    count,
    default,
    materialize,
)
from odeem.query import _load, _load_many
from pydantic import AliasChoices, AliasPath, ConfigDict, Field, ValidationError, model_validator
from pydantic.alias_generators import to_camel
from test_read_paths import RAW


class Geo(Embedded):
    model_config = ConfigDict(alias_generator=to_camel)

    lat_deg: Attr[float]


class Address(Embedded):
    city: Attr[str] = Field(alias="ciudad")
    zip: Attr[Annotated[str | None, BsonName("z")]] = Field(default=None, alias="cp")
    geo: Attr[Geo | None] = Field(default=None, validation_alias=AliasPath("position", 0))


class Checked(Embedded):
    """A validator of its own: read without the shortcut."""

    low: Attr[int] = Field(alias="min")
    high: Attr[int] = Field(validation_alias=AliasChoices("max", "top"))

    @model_validator(mode="after")
    def ordered(self) -> Self:
        assert self.low <= self.high
        return self


class Crossed(Embedded):
    """Each alias is the name of the other field."""

    a: Attr[int] = Field(alias="b")
    b: Attr[int] = Field(alias="a")


class Card(Embedded):
    kind: Attr[Literal["card"]] = Field(default="card", alias="type")
    last4: Attr[str] = Field(alias="lastFour")


class Cash(Embedded):
    kind: Attr[Literal["cash"]] = Field(default="cash", alias="type")


class Customer(Model, collection="customers"):
    id: Attr[str]
    name: Attr[str] = Field(alias="fullName")
    address: Attr[Address]
    others: Attr[list[Address]]
    by_name: Attr[dict[str, Address]]
    checked: Attr[Checked]
    crossed: Attr[Crossed]
    method: Attr[Annotated[Card | Cash, Field(discriminator="kind")]]
    revision: Attr[Annotated[int, Revision()]] = default(0)


class Place(Contract[Address]):
    city: Attr[str]


class CustomerPlace(Contract[Customer]):
    name: Attr[str]
    address: Place
    crossed: Attr[Crossed]


class CustomerPatch(Contract[Customer]):
    address: Place


def rome(**changes: Any) -> Address:
    return Address.model_validate({"ciudad": "Rome", "cp": "1", **changes})


def customer(id: str = "ada") -> Customer:
    return Customer.model_validate(
        {
            "id": id,
            "fullName": "Ada",
            "address": rome(position=[{"latDeg": 41.9}]),
            "others": [rome(), rome(cp=None)],
            "by_name": {"home": rome()},
            "checked": {"min": 1, "max": 2},
            "crossed": {"b": 1, "a": 2},
            "method": {"type": "card", "lastFour": "4242"},
        }
    )


STORED: dict[str, Any] = {
    "_id": "ada",
    "name": "Ada",
    "address": {"city": "Rome", "z": "1", "geo": {"lat_deg": 41.9}},
    "others": [
        {"city": "Rome", "z": "1", "geo": None},
        {"city": "Rome", "z": None, "geo": None},
    ],
    "by_name": {"home": {"city": "Rome", "z": "1", "geo": None}},
    "checked": {"low": 1, "high": 2},
    "crossed": {"a": 1, "b": 2},
    "method": {"kind": "card", "last4": "4242"},
    "revision": 0,
}


async def test_round_trip(db: OdeemContext) -> None:
    assert await Customer.insert(customer(), using=db) == customer()
    assert await db.database["customers"].find_one() == STORED
    assert await Customer.find().to_list(using=db) == [customer()]
    assert await Customer.find().aggregate([], Customer).to_list(using=db) == [customer()]

    [found] = await Customer.find().select(CustomerPlace).to_list(using=db)
    assert (found.name, found.address.city) == ("Ada", "Rome")
    assert (found.crossed.a, found.crossed.b) == (1, 2)


async def test_writes(db: OdeemContext) -> None:
    [entity] = await Customer.insert_many([customer()], using=db)
    assert not await entity.save(using=db)
    entity.address.city = "Oslo"
    entity.crossed.a = 7
    assert await entity.save(using=db)
    where = Customer.update().where(Customer.id.eq("ada"))
    await where.set(Customer.address.at(Address.zip), "9").one(using=db)
    await where.set(Customer.method, Cash()).one(using=db)
    stored = await db.database["customers"].find_one()
    assert stored == STORED | {
        "address": {"city": "Oslo", "z": "9", "geo": {"lat_deg": 41.9}},
        "crossed": {"a": 7, "b": 2},
        "method": {"kind": "cash"},
        "revision": 3,
    }
    entity = await Customer.find().one(using=db)
    entity.name = "Eva"
    await entity.replace(using=db)
    assert await db.database["customers"].find_one() == stored | {"name": "Eva", "revision": 4}

    await where.apply(CustomerPatch(address=Place(city="Lima"))).one(using=db)
    assert (await Customer.find().one(using=db)).address.city == "Lima"

    new = Customer.update().where(Customer.id.eq("eva")).set(Customer.name, "Eva")
    await new.or_insert(customer("eva")).one(using=db)
    assert (await Customer.find().where(Customer.id.eq("eva")).one(using=db)).name == "Eva"


def test_both_reading_paths() -> None:
    class Simple(Model, collection="simple"):
        id: Attr[str]
        crossed: Attr[list[Crossed]]
        geo: Attr[Geo] = Field(alias="where")

    document = {"_id": "a", "crossed": [{"a": 1, "b": 2}], "geo": {"lat_deg": 1.5}}
    [fast] = _load_many(Simple, [RawBSONDocument(bson.encode(document), RAW)])
    assert fast == _load(Simple, Simple, document)
    assert (fast.crossed[0].a, fast.crossed[0].b, fast.geo.lat_deg) == (1, 2, 1.5)


def test_creation_from_a_contract() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)

    class Pair(Model, collection="pairs"):
        id: Attr[str]
        a: Attr[int] = Field(alias="b")
        b: Attr[int] = Field(alias="a")

    class PairCreate(Contract[Pair]):
        id: Attr[str]
        a: Attr[int]

    pair = materialize(Pair, PairCreate(id="1", a=1), now=now, internal={"b": 2})
    assert (pair.a, pair.b) == (1, 2)

    class Home(Model, collection="homes"):
        id: Attr[str]
        address: Attr[Address]

    class HomeCreate(Contract[Home]):
        id: Attr[str]

    # A dict may use the alias, as it does to build the model, or the name.
    for key in ("ciudad", "city"):
        internal = {"address": {key: "Rome"}}
        home = materialize(Home, HomeCreate(id="1"), now=now, internal=internal)
        assert home.address.city == "Rome"


async def test_result_of_a_group(db: OdeemContext) -> None:
    class ByName(Group[Customer]):
        model_config = ConfigDict(alias_generator=to_camel)

        full_name: Attr[str] = Customer.name.key()
        how_many: Attr[int] = count()

    await Customer.insert(customer(), using=db)
    [row] = await Customer.find().group(ByName).to_list(using=db)
    assert (row.full_name, row.how_many) == ("Ada", 1)


def test_data_from_outside_still_needs_the_alias() -> None:
    with pytest.raises(ValidationError, match="ciudad"):
        Address.model_validate({"city": "Rome"})
