"""Miembros de un Enum dentro de Literal: lo que se guarda se debe poder leer."""

from enum import Enum, IntEnum, StrEnum
from typing import Any, Literal

import pytest
from bson import Int64
from odeem import Attr, Contract, Embedded, Model, OdeemContext, default, default_factory
from odeem.codec import decode, encode
from pydantic import ValidationError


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
    # True == 1 en Python, pero no es lo que se guardó.
    assert decode(Item, {**stored, "rank": True})["rank"] is True
