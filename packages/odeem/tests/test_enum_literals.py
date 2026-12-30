"""Enum members inside Literal: what is stored must be readable."""

from enum import Enum, IntEnum, StrEnum
from typing import Annotated, Any, Literal

import bson
import pytest
from bson import Int64
from odeem import Attr, Contract, Embedded, Model, OdeemContext, default, default_factory
from odeem.codec import decode, encode
from odeem.errors import InvalidModelError, InvalidValueError
from pydantic import Field, ValidationError


class Color(Enum):
    RED = "red"
    BLUE = "blue"


class Level(IntEnum):
    LOW = 1


class Size(StrEnum):
    BIG = "big"


class Part(Embedded):
    color: Attr[Literal[Color.RED]]


class Item(Model, collection="items"):
    id: Attr[str]
    color: Attr[Literal[Color.RED, Color.BLUE]]
    size: Attr[Literal[Size.BIG] | None] = default(None)
    level: Attr[int | Literal[Color.RED]] = default(0)
    rank: Attr[Literal[Level.LOW]] = default(Level.LOW)
    mixed: Attr[Literal["red", Color.RED] | None] = default(None)
    text: Attr[str | Literal[Color.RED]] = default("")
    many: Attr[list[Literal[Color.RED, Color.BLUE]]] = default_factory(list[Any])
    by_key: Attr[dict[str, Literal[Color.RED]]] = default_factory(dict[str, Any])
    part: Attr[Part | None] = default(None)


class ItemRow(Contract[Item]):
    color: Literal[Color.RED, Color.BLUE]
    many: list[Literal[Color.RED, Color.BLUE]]


def item() -> Item:
    return Item(
        id="a",
        color=Color.BLUE,
        size=Size.BIG,
        level=Color.RED,
        many=[Color.RED, Color.BLUE],
        by_key={"k": Color.RED},
        part=Part(color=Color.RED),
    )


async def test_what_is_stored_can_be_read(db: OdeemContext) -> None:
    async with db:
        assert await Item.insert(item()) == item()
        found = await Item.find().where(Item.color.eq(Color.BLUE)).one()
        assert found == item()
        assert found.color is Color.BLUE
        assert found.rank is Level.LOW
        found.color = Color.RED
        assert await found.save()
        assert not await found.save()
        row = await Item.find().select(ItemRow).one()
        assert (row.color, row.many) == (Color.RED, [Color.RED, Color.BLUE])


def test_other_values_stay_as_they_are() -> None:
    stored = encode(item())
    read = decode(Item, {**stored, "rank": Int64(1), "level": 3, "mixed": "red", "text": "red"})
    assert read["rank"] is Level.LOW
    assert (read["level"], read["mixed"], read["text"]) == (3, "red", "red")
    for wrong in ("green", 1, True, None, ["red"]):
        with pytest.raises(ValidationError):
            Item.model_validate(decode(Item, {**stored, "color": wrong}))
    # True == 1 in Python, but it is not what was stored.
    assert decode(Item, {**stored, "rank": True})["rank"] is True


RED, LOW, BIG = Color.RED, Level.LOW, Size.BIG


@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize(
    ("tp", "values"),
    [
        (Color, [RED, Color.BLUE]),
        (Level, [LOW]),
        (Size, [BIG]),
        (Literal[Color.RED], [RED]),
        (Literal[Level.LOW], [LOW]),
        (Literal[Size.BIG], [BIG]),
        (Literal[Color.RED, "blue", 3], [RED, "blue", 3]),
        (Literal["red", Color.BLUE], ["red", Color.BLUE]),
        (Literal[Color.RED] | Literal[Level.LOW] | None, [RED, LOW, None]),
        (int | Literal[Color.RED], [1, RED]),
        (bool | Literal[Color.RED], [True, RED]),
        (Annotated[Literal[Color.RED], Field(description="x")], [RED]),
        (list[Literal[Color.RED, 1]], [[RED, 1]]),
        (list[list[Literal[Level.LOW]]], [[[LOW], []]]),
        (dict[str, list[Literal[Color.RED]]], [{"k": [RED]}]),
        (dict[Literal[Size.BIG], int], [{BIG: 1}]),
        (set[Literal[Color.RED]], [{RED}]),
        (tuple[Literal[Color.RED], int], [(RED, 1)]),
    ],
)
def test_reading_undoes_writing(tp: Any, values: list[Any], lazy: bool) -> None:
    model: Any = type(
        "Holds",
        (Model,),
        {"__annotations__": {"id": Attr[str], "v": Attr[tp]}, "__module__": __name__},
    )
    for value in values:
        stored = bson.decode(bson.encode(encode(model(id="a", v=value))))
        read = model.model_validate(decode(model, stored, lazy=lazy)).v
        assert (read, repr(read)) == (value, repr(value))
        assert encode(read) == stored["v"]


@pytest.mark.parametrize("tp", [Literal[Level.LOW], Level, Literal[1]])
def test_historical_numbers(tp: Any) -> None:
    """A member of an enum of numbers accepts the same stored values as its number."""
    model: Any = type(
        "Holds",
        (Model,),
        {"__annotations__": {"id": Attr[str], "v": Attr[tp]}, "__module__": __name__},
    )
    # MongoDB has several types for the number one, and Pydantic takes all of them.
    for stored in (1, Int64(1), 1.0, True):
        assert encode(model.model_validate(decode(model, {"_id": "a", "v": stored}))) == {
            "_id": "a",
            "v": 1,
        }
    for stored in (2, Int64(2), 1.5, False):
        with pytest.raises(ValidationError):
            model.model_validate(decode(model, {"_id": "a", "v": stored}))


async def test_queries_send_the_stored_value(db: OdeemContext) -> None:
    async with db:
        await Item.insert(item())
        for expr in (
            Item.color.in_([Color.RED, Color.BLUE]),
            Item.many.contains(Color.RED),
            Item.rank.eq(Level.LOW),
            Item.part.at(Part.color).eq(Color.RED),
        ):
            assert await Item.find().where(expr).count() == 1
        assert Item.find().where(Item.rank.eq(Level.LOW)).compile().filter == {"rank": {"$eq": 1}}
        with pytest.raises(InvalidValueError):
            Item.find().where(Item.part.at(Part.color).eq(Color.BLUE)).compile()  # type: ignore[arg-type]
        assert (await Item.find().one()).model_dump(mode="json")["many"] == ["red", "blue"]


def test_an_enum_is_not_a_discriminator() -> None:
    class Big(Embedded):
        size: Attr[Literal[Size.BIG]]

    class Small(Embedded):
        size: Attr[Literal["small"]]

    with pytest.raises(InvalidModelError, match="Literal of str or int"):

        class Holds(Model):
            id: Attr[str]
            part: Attr[Annotated[Big | Small, Field(discriminator="size")]]
