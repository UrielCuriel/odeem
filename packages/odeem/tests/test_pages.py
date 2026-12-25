"""P4: conteo, orden total y paginación por cursor (A18)."""

import base64
import itertools
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, Literal

import bson
import pytest
from bson import Decimal128, Int64, ObjectId
from odeem import (
    Attr,
    BsonName,
    Contract,
    Embedded,
    Internal,
    Model,
    OdeemContext,
    Ref,
    default,
    default_factory,
)
from odeem.errors import InvalidCursorError, InvalidQueryError, NoActiveContextError

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class Level(Enum):
    LOW = 1
    HIGH = 2


class Origin(Embedded):
    city: Attr[Annotated[str | None, BsonName("c")]] = default(None)
    zone: Attr[int] = default(0)


class Item(Model, collection="items"):
    id: Attr[int]
    name: Attr[str | None] = default(None)
    price: Attr[int | float | Decimal | None] = default(0)
    level: Attr[Level] = default(Level.LOW)
    state: Attr[Literal["on", "off"]] = default("on")
    when: Attr[datetime | None] = default(None)
    origin: Attr[Annotated[Origin | None, BsonName("o")]] = default(None)
    parent: Attr[Ref[Item] | None] = default(None)
    tags: Attr[list[str]] = default_factory(list[str])
    origins: Attr[list[Origin]] = default_factory(list[Origin])
    mixed: Attr[int | str] = default(0)
    secret: Attr[Annotated[int, Internal()]] = default(0)


class OriginZone(Contract[Origin]):
    zone: int


class ItemName(Contract[Item]):
    name: str | None


class ItemZone(Contract[Item]):
    origin: OriginZone | None


async def walk(query: Any, size: int) -> list[Any]:
    items: list[Any] = []
    after: str | None = None
    while True:
        page = await query.page(size, after)
        assert len(page.items) == size or page.next is None
        items += page.items
        after = page.next
        if after is None:
            return items


def test_compile_page_offline() -> None:
    query = Item.find().where(Item.state.eq("on")).sort(Item.name.desc())
    (command,) = query.compile_page(10)
    assert (command.sort, command.limit) == ((("name", -1), ("_id", -1)), 11)
    assert command.filter == query.compile().filter
    assert Item.find().compile_page(1)[0].sort == (("_id", 1),)
    by_id = Item.find().sort(Item.id.desc(), Item.name.asc())
    assert by_id.compile_page(1)[0].sort == (("_id", -1),)


def test_unsupported_orders_and_sizes() -> None:
    with pytest.raises(InvalidQueryError, match="at least 1"):
        Item.find().compile_page(0)
    for query in (Item.find().skip(1), Item.find().limit(1)):
        with pytest.raises(InvalidQueryError, match="skip"):
            query.compile_page(5)
    cases = [
        (Item.tags, "single scalar"),
        (Item.origin, "single scalar"),
        (Item.mixed, "single scalar"),
        (Item.origins.at(Origin.zone), "inside a list"),
        (Item.secret, "internal"),
    ]
    for field, message in cases:
        with pytest.raises(InvalidQueryError, match=message):
            Item.find().sort(field.asc()).compile_page(5)
    with pytest.raises(InvalidQueryError, match="repeated"):
        Item.find().sort(Item.name.asc(), Item.name.desc()).compile_page(5)


async def test_every_page_follows_the_order_of_the_server(db: OdeemContext) -> None:
    """Con empates, null, claves ausentes y NaN, las páginas suman lo mismo que la lista."""
    missing = object()
    prices = [missing, None, math.nan, Decimal128("NaN"), -math.inf, 1, 1.5, Int64(1), math.inf]
    prices.append(Decimal128("1.25"))
    names = [missing, None, "", "a", "b"]
    origins = [missing, None, {}, {"c": None}, {"c": "x"}, {"c": "y"}]
    rows: list[dict[str, Any]] = []
    for number, (price, name, origin) in enumerate(itertools.product(prices, names, origins)):
        row = {
            "_id": number * 7919 % 1009,
            "price": price,
            "name": name,
            "o": origin,
            "level": number % 2 + 1,
            "when": NOW + timedelta(days=number % 3) if number % 5 else None,
            "parent": number % 4 or None,
        }
        rows.append({k: v for k, v in row.items() if v is not missing})
    await db.database["items"].insert_many(rows)

    fields = [
        Item.price,
        Item.name,
        Item.origin.at(Origin.city),
        Item.level,
        Item.when,
        Item.parent,
    ]
    orders = [(f.asc(),) for f in fields] + [(f.desc(),) for f in fields]
    orders += [
        (Item.price.desc(), Item.name.asc()),
        (Item.name.desc(), Item.origin.at(Origin.city).asc(), Item.price.asc()),
    ]
    async with db:
        for order in orders:
            query = Item.find().sort(*order)
            sort = list(query.compile_page(1)[0].sort)
            expected = [d["_id"] async for d in db.database["items"].find({}, sort=sort)]
            assert [i.id for i in await walk(query, 37)] == expected, sort


async def test_a_page_reads_only_what_it_returns(db: OdeemContext) -> None:
    """Con el índice adecuado, el coste no crece con la posición ni con lo que queda detrás."""
    rows = db.database["items"]
    start = [{"_id": n, "when": NOW + timedelta(n // 2), "price": n % 9} for n in range(3000)]
    await rows.insert_many([{**row, "state": "on"} for row in start])
    orders = [
        ([("when", -1), ("_id", -1)], (Item.when.desc(),)),
        ([("when", 1), ("_id", 1)], (Item.when.asc(),)),
        ([("price", -1), ("when", 1), ("_id", 1)], (Item.price.desc(), Item.when.asc())),
    ]
    for keys, order in orders:
        for base in ([], [Item.state.eq("on")]):
            await rows.drop_indexes()
            await rows.create_index([*([("state", 1)] if base else []), *keys])
            query = Item.find().where(*base).sort(*order)
            after = (await query.page(1500, using=db)).next
            command = query.compile_page(20, after)[0]
            find = {
                "find": "items",
                "filter": command.filter,
                "sort": dict(command.sort),
                "limit": command.limit,
            }
            plan = await db.database.command("explain", find, verbosity="executionStats")
            assert plan["executionStats"]["nReturned"] == 21
            assert plan["executionStats"]["totalKeysExamined"] <= 25, (keys, base)
            assert plan["executionStats"]["totalDocsExamined"] <= 25, (keys, base)


async def test_a18_count_and_pages_share_the_filter(db: OdeemContext) -> None:
    async with db:
        for number in range(9):
            await Item.insert(Item(id=number, name="ab"[number % 2]))
        query = Item.find().where(Item.name.eq("a")).sort(Item.name.asc())
        items = await walk(query, 2)
        assert len(items) == await query.count() == len(await query.to_list()) == 5
        exact = await query.page(5)
        assert len(exact.items) == 5 and exact.next is None
        empty = await query.where(Item.id.lt(0)).page(5)
        assert (empty.items, empty.next) == ([], None)


async def test_changes_between_pages(db: OdeemContext) -> None:
    async with db:
        for number in range(0, 10, 2):
            await Item.insert(Item(id=number, name="x"))
        query = Item.find().sort(Item.name.asc())
        first = await query.page(2)
        # Se borra el documento del cursor y se inserta uno antes: con skip se repetiría.
        await Item.delete().where(Item.id.eq(2)).one()
        await Item.insert(Item(id=1, name="x"))
        await Item.insert(Item(id=3, name="x"))
        second = await query.page(10, first.next)
        assert [i.id for i in second.items] == [3, 4, 6, 8]


async def test_projection_does_not_need_the_sort_fields(db: OdeemContext) -> None:
    async with db:
        for number in range(4):
            origin = Origin(city=str(number), zone=number)
            await Item.insert(Item(id=number, name=f"n{number}", origin=origin))
        by_city = Item.find().sort(Item.origin.at(Origin.city).desc())
        names = await walk(by_city.select(ItemName), 1)
        assert names == [ItemName(name=f"n{n}") for n in (3, 2, 1, 0)]
        zones = await walk(by_city.select(ItemZone), 3)
        assert [z.origin.zone for z in zones] == [3, 2, 1, 0]
        # Una entidad leída por página se puede guardar.
        item = (await by_city.page(1)).items[0]
        item.name = "new"
        assert await item.save() is True


def forge(**data: Any) -> str:
    return base64.urlsafe_b64encode(bson.encode(data)).decode().rstrip("=")


async def test_cursors_from_a_client_are_not_trusted(db: OdeemContext) -> None:
    query = Item.find().sort(Item.name.asc())
    async with db:
        for number in range(3):
            await Item.insert(Item(id=number, name="x"))
        cursor = (await query.page(1)).next
    assert cursor is not None
    good = bson.decode(base64.urlsafe_b64decode(cursor + "=="))
    bad = [
        "",
        "ñ",
        "a",
        "!!!!",
        cursor[:-6],
        forge(),
        forge(o=good["o"]),
        forge(o=good["o"], v=["x"]),
        forge(o=good["o"], v=["x", None]),
        forge(o=good["o"], v=[{"$gt": ""}, 1]),
        forge(o=good["o"], v=["x", {"$ne": 1}]),
        forge(o=good["o"], v=[bson.Regex("x"), 1]),
    ]
    for value in bad:
        with pytest.raises(InvalidCursorError):
            query.compile_page(1, value)
    for other in (Item.find(), Item.find().sort(Item.name.desc())):
        with pytest.raises(InvalidCursorError, match="another sort"):
            other.compile_page(1, cursor)
    with pytest.raises(NoActiveContextError):
        await query.page(1, cursor)


async def test_objectid_identity(db: OdeemContext) -> None:
    class Log(Model, collection="logs"):
        id: Attr[ObjectId]
        model_config = {"arbitrary_types_allowed": True}

    async with db:
        for _ in range(5):
            await Log.insert(Log(id=ObjectId()))
        assert len({log.id for log in await walk(Log.find(), 2)}) == 5
