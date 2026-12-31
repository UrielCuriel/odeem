"""Every way of reading a document gives the same entity, and the same `save()` afterwards."""

import copy
import random
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum, IntEnum, StrEnum
from itertools import count
from typing import Annotated, Any, Literal, Self
from uuid import UUID, uuid4

import bson
import pytest
from annotated_types import BaseMetadata
from bson import Decimal128, Int64, ObjectId
from bson.raw_bson import RawBSONDocument
from odeem import (
    Attr,
    BsonName,
    Contract,
    Embedded,
    Kind,
    Model,
    OdeemContext,
    Ref,
    Revision,
    default,
    default_factory,
    save_command,
)
from odeem.codec import decode
from odeem.context import CODEC, RAW
from odeem.query import _load, _load_many, _repair, _repairs
from odeem.state import kept_by, remember, snapshot_of
from odeem.stored import only_known_validation
from pydantic import AfterValidator, ConfigDict, Field, field_validator, model_validator
from pydantic_core import core_schema

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


class Size(IntEnum):
    ONE = 1
    TWO = 2


class Plain(Enum):
    A = "a"


def positive(value: int) -> int:
    if value < 0:
        raise ValueError("negative")
    return abs(value)


def ordered(value: list[Point]) -> list[Point]:
    return sorted(value, key=lambda point: point.x)


class Point(Embedded):
    x: Attr[Annotated[int, Field(ge=0)]]
    y: Attr[float] = default(0.5)


class Circle(Embedded):
    kind: Attr[Literal["circle"]]
    radius: Attr[Annotated[float, Field(gt=0)]]
    center: Attr[Point | None] = default(None)


class Square(Embedded):
    kind: Attr[Literal["square"]]
    side: Attr[int]
    price: Attr[Decimal] = default(Decimal(1))


class Line(Embedded):
    kind: Attr[Literal["line"]]
    points: Attr[list[Point]]


type Outline = Annotated[Circle | Line, Field(discriminator="kind")]
type Shape = Annotated[Circle | Square, Field(discriminator="kind")]


class Drawing(Model, collection="drawings"):
    id: Attr[int]
    revision: Attr[Annotated[int, Revision()]] = default(0)
    main: Attr[Annotated[Circle | Square | None, Field(discriminator="kind")]] = default(None)
    shapes: Attr[list[Shape]]
    outlines: Attr[list[Outline]]
    points: Attr[list[Point]] = default_factory(list[Point])


class Checked(Model, collection="checked"):
    id: Attr[int]
    size: Attr[Annotated[int, AfterValidator(positive)]] = default(1)
    points: Attr[Annotated[list[Point], AfterValidator(ordered)]] = default_factory(list[Point])


class Tag(Embedded):
    name: Attr[str]
    plain: Attr[Literal[Plain.A]]


class Titled(Embedded):
    name: Attr[str]
    # Read without its own name, it would silently be the default.
    title: Attr[Annotated[str, BsonName("t")]] = default("")


class Labels(Model, collection="labels"):
    id: Attr[str]
    color: Attr[Color]
    size: Attr[Size]
    plain: Attr[Plain]
    red: Attr[Literal[Color.RED]]
    mixed: Attr[Literal[Size.ONE, "x", 7] | None]
    many: Attr[list[Literal[Color.RED, Color.BLUE]]]
    by_name: Attr[dict[str, Color]]
    number: Attr[int | str]
    flag: Attr[bool]
    # Unlike the others, this member is not equal to its value.
    only: Attr[Literal[Plain.A]]
    nested: Attr[list[Tag]]
    titled: Attr[list[Titled]]


class Node(Embedded):
    name: Attr[str]
    next: Attr[Node | None] = default(None)
    rest: Attr[list[Node]] = default_factory(list["Node"])


class Graph(Model, collection="graphs"):
    id: Attr[int]
    root: Attr[Node | None]
    owner: Attr[Ref[Labels] | None] = default(None)
    extra: Attr[dict[str, Any]] = default_factory(dict[str, Any])
    seen_at: Attr[Annotated[datetime | None, BsonName("s")]] = default(None)


class Hooked(Embedded):
    value: Attr[int]

    def model_post_init(self, context: Any, /) -> None:
        self.value += 1


class WithHook(Model, collection="hooks"):
    id: Attr[int]
    items: Attr[list[Hooked]]


class Event(Model, collection="events"):
    id: Attr[int]
    kind: Attr[Annotated[str, Kind()]]
    at: Attr[Point]


class Click(Event, kind="click"):
    button: Attr[int] = default(0)


class View(Event, kind="view"):
    pages: Attr[list[Point]]


CIRCLE = {"kind": "circle", "radius": 1.5, "center": {"x": 1, "y": 2.0}}
SQUARE = {"kind": "square", "side": 2, "price": Decimal128("3.10")}
NODE = {"name": "a", "next": {"name": "b"}, "rest": [{"name": "c", "next": None, "rest": []}]}
STORED: list[tuple[type[Model], dict[str, Any]]] = [
    (
        Drawing,
        {
            "_id": 1,
            "revision": 3,
            "main": CIRCLE,
            "shapes": [CIRCLE, SQUARE],
            "outlines": [CIRCLE, {"kind": "line", "points": [{"x": 3}]}],
            "points": [{"x": 1, "y": 1.0}, {"x": 2}],
        },
    ),
    (
        Labels,
        {
            "_id": "l",
            "color": "red",
            "size": 2,
            "plain": "a",
            "red": "red",
            "mixed": 1,
            "many": ["red", "blue"],
            "by_name": {"k": "blue"},
            "number": 5,
            "flag": True,
            "only": "a",
            "nested": [{"name": "n", "plain": "a"}],
            "titled": [{"name": "n", "t": "T"}, {"name": "m"}],
        },
    ),
    (Graph, {"_id": 1, "root": NODE, "owner": "l", "extra": {"a": [NOW, {"b": 1}]}, "s": NOW}),
    (WithHook, {"_id": 1, "items": [{"value": 1}, {"value": 2}]}),
    (Event, {"_id": 1, "kind": "click", "at": {"x": 1, "y": 1.0}, "button": 2}),
    (Event, {"_id": 1, "kind": "view", "at": {"x": 1}, "pages": [{"x": 1, "y": 1.0}]}),
    (Checked, {"_id": 1, "size": 2, "points": [{"x": 2, "y": 1.0}, {"x": 1}]}),
]
IDS = ["unions", "enums", "recursive", "hook", "click", "view", "validators"]

VALUES: list[Any] = [
    None, True, False, -1, 0, 1, 2, 7, Int64(1), Int64(2**40), 1.0, 1.5, float("inf"), "", "1",
    "red", "x", "circle", "square", "view", b"x", NOW, ObjectId(), Decimal128("1"),
    Decimal128("1.5"), Decimal128("NaN"), [], {}, ["red"], [Decimal128("1")], [None], {"x": 1},
    dict(CIRCLE), dict(SQUARE), {"x": Int64(1), "y": Decimal128("2")},
]  # fmt: skip


def containers(value: Any) -> list[Any]:
    inner = value.values() if isinstance(value, dict) else value
    return [value, *(c for v in inner if isinstance(v, (dict, list)) for c in containers(v))]


def altered(rng: random.Random, original: dict[str, Any]) -> dict[str, Any]:
    document = copy.deepcopy(original)
    for _ in range(rng.choice([0, 1, 1, 2])):
        target = rng.choice([c for c in containers(document) if c])
        key = rng.choice(list(target) if isinstance(target, dict) else range(len(target)))
        match rng.choice(["replace", "remove", "unknown"]):
            case "replace":
                target[key] = copy.deepcopy(rng.choice(VALUES))
            case "remove":
                del target[key]
            case _ if isinstance(target, dict):
                target[rng.choice(["unknown", "deep"])] = copy.deepcopy(rng.choice(VALUES))
            case _:
                target.append(copy.deepcopy(rng.choice(VALUES)))
    # As the driver gives it, e.g. an Int64 that is not one.
    return bson.decode(bson.encode(document, codec_options=CODEC), CODEC)


def reference(model: type[Model], document: dict[str, Any]) -> Any:
    """Decode everything and keep the document, which is the simplest way to be right."""
    from odeem.meta import model_of

    if model.__odeem_root__ is not None and model.__odeem_kind__ is None:
        model = model_of(model.__odeem_root__, document)
    missing: list[str] = []
    entity = model.model_validate(decode(model, document, missing))
    remember(entity, document, filled=bool(missing))
    return entity


def one(model: type[Model], document: dict[str, Any]) -> Any:
    return _load(model, model, document)


def listed(model: type[Model], document: dict[str, Any]) -> Any:
    raw = RawBSONDocument(bson.encode(document, codec_options=CODEC), RAW)
    return _load_many(model, [raw])[0]


def copied(model: type[Model], document: dict[str, Any]) -> Any:
    return copy.deepcopy(listed(model, document))


def outcome(read: Callable[[], Any]) -> tuple[Any, ...]:
    from odeem.errors import OdeemError

    try:
        value = read()
    except (ValueError, OdeemError) as error:
        return type(error), str(error)
    return type(value), repr(value)


def change(entity: Any, rng: random.Random) -> None:
    """Change values in place, at any depth, as an application would."""
    for name in type(entity).model_fields:
        value = getattr(entity, name)
        if name in ("id", "kind", "revision") or rng.random() < 0.5:
            continue
        if isinstance(value, list) and value:
            rng.choice([value.pop, value.reverse, lambda v=value: v.append(v[0])])()
        elif isinstance(value, dict):
            value["new"] = "red"
        elif isinstance(value, Embedded):
            change(value, rng)
        elif type(value) is int:
            setattr(entity, name, value + 1)


def written(entity: Any, seed: int) -> tuple[Any, ...]:
    change(entity, random.Random(seed))
    return outcome(lambda: save_command(entity, now=NOW))


@pytest.mark.parametrize("read", [one, listed, copied])
@pytest.mark.parametrize(("model", "original"), STORED, ids=IDS)
def test_same_entity_and_same_save(
    model: type[Model], original: dict[str, Any], read: Callable[..., Any]
) -> None:
    rng = random.Random(1)
    valid = 0
    for seed in range(400):
        document = altered(rng, original)
        before = repr(document)
        expected = outcome(lambda d=document: reference(model, d))
        assert outcome(lambda d=document: read(model, d)) == expected, document
        assert repr(document) == before
        if not issubclass(expected[0], Model):
            continue
        valid += 1
        right, found = reference(model, document), read(model, document)
        left, other = snapshot_of(right), snapshot_of(found)
        assert left is not None and other is not None
        assert repr(other.stored) == repr(left.stored)
        # Not even an entity without changes may differ: `save()` would write by itself.
        assert outcome(lambda e=found: save_command(e, now=NOW)) == outcome(
            lambda e=right: save_command(e, now=NOW)
        )
        assert written(found, seed) == written(right, seed), document
    assert valid > 100


class Stamped(Embedded):
    name: Attr[str]
    token: Attr[UUID] = default_factory(uuid4)


class Stamps(Model, collection="stamps"):
    id: Attr[int]
    items: Attr[list[Stamped]]
    one: Attr[Stamped | None] = default(None)
    token: Attr[UUID] = default_factory(uuid4)


@pytest.mark.parametrize("read", [one, listed, copied])
@pytest.mark.parametrize("lacking", ["items", "one", "token"])
def test_what_a_default_filled_in_is_not_a_change(read: Callable[..., Any], lacking: str) -> None:
    item = {"name": "a", "token": uuid4()}
    document: dict[str, Any] = {"_id": 1, "items": [dict(item)], "one": item, "token": uuid4()}
    assert save_command(read(Stamps, document), now=NOW) is None
    match lacking:
        case "items":
            del document["items"][0]["token"]
        case "one":
            del document["one"]["token"]
        case _:
            del document["token"]
    entity = read(Stamps, document)
    assert save_command(entity, now=NOW) is None
    entity.items[0].name = "b"
    command = save_command(entity, now=NOW)
    assert command is not None
    assert list(command.update["$set"]) == ["items"]


ticks = count(1)


def ticking(value: int) -> int:
    """Fill in something else every time, as one that looks at the clock would."""
    return value or next(ticks)


def moved(value: Later) -> Later:
    value.count = ticking(value.count)
    return value


class Later(Embedded):
    kind: Attr[Literal["held"]]
    count: Attr[int] = default(0)


class Ticked(Embedded):
    kind: Attr[Literal["held"]]
    count: Attr[Annotated[int, AfterValidator(ticking)]] = Field(default=0, validate_default=True)


class TickedByConfig(Embedded):
    model_config = ConfigDict(validate_default=True)
    kind: Attr[Literal["held"]]
    count: Attr[Annotated[int, AfterValidator(ticking)]] = default(0)


class TickedByMethod(Embedded):
    model_config = ConfigDict(validate_default=True)
    kind: Attr[Literal["held"]]
    count: Attr[int] = default(0)

    @field_validator("count")
    @classmethod
    def tick(cls, value: int) -> int:
        return ticking(value)


class TickedByModel(Embedded):
    kind: Attr[Literal["held"]]
    count: Attr[int] = default(0)

    @model_validator(mode="after")
    def tick(self) -> Self:
        self.count = ticking(self.count)
        return self


class Ticking(BaseMetadata):
    def __get_pydantic_core_schema__(self, source: Any, handler: Any) -> Any:
        return core_schema.no_info_after_validator_function(ticking, handler(source))


class TickedByMark(Embedded):
    kind: Attr[Literal["held"]]
    count: Attr[Annotated[int, Ticking()]] = Field(default=0, validate_default=True)


class Built(Embedded):
    """The factory is what changes, and it is inside another value."""

    kind: Attr[Literal["held"]]
    counts: Attr[dict[str, int]] = default_factory(lambda: {"a": next(ticks)})


type Moved = Annotated[Later, AfterValidator(moved)]


@pytest.mark.parametrize(
    "item",
    [Ticked, TickedByConfig, TickedByMethod, TickedByModel, TickedByMark, Built, Moved],
    ids=str,
)
@pytest.mark.parametrize("place", ["list", "one", "dict", "union"])
async def test_a_default_that_changes_is_not_written_by_itself(
    db: OdeemContext, item: Any, place: str
) -> None:
    kinds: dict[str, Any] = {
        "list": list[item],
        "one": item | None,
        "dict": dict[str, item],
        "union": list[Annotated[item | Square, Field(discriminator="kind")]],
    }

    class Holder(Model, collection="holders"):
        id: Attr[int]
        revision: Attr[Annotated[int, Revision()]] = default(0)
        note: Attr[str] = default("")
        held: Attr[kinds[place]]  # type: ignore[valid-type]

    old = {"kind": "held"}
    held = {"list": [old], "one": old, "dict": {"k": old}, "union": [old]}[place]
    document = {"_id": 1, "revision": 0, "note": "", "held": held}
    collection = db.database["holders"]
    await collection.insert_one(document)
    before = await collection.find_one({"_id": 1})
    async with db:
        for read in (Holder.find().one, Holder.find().to_list):
            found = await read()
            entity = found[0] if isinstance(found, list) else found
            await entity.save()
            assert await collection.find_one({"_id": 1}) == before
            entity.note += "x"
            await entity.save()
            stored = await collection.find_one({"_id": 1})
            assert stored is not None
            assert stored["held"] == held
            assert stored["note"] == entity.note
            await collection.replace_one({"_id": 1}, document)


def test_the_fast_path_is_what_runs() -> None:
    # Otherwise the comparison above would say nothing about it.
    assert all(map(only_known_validation, (Drawing, Labels, Graph, WithHook, Click, View, Stamps)))
    entity = listed(Drawing, STORED[0][1] | {"points": []})
    assert type(kept_by(entity)) is not dict


class CirclePart(Contract[Circle]):
    kind: Literal["circle"]
    radius: float


class DrawingPart(Contract[Drawing]):
    id: int
    shapes: list[Shape]
    points: list[Point]


class PointPart(Contract[Point]):
    x: int


class EventPart(Contract[Event]):
    kind: str
    at: PointPart


class LabelsPart(Contract[Labels]):
    red: Literal[Color.RED]
    many: list[Literal[Color.RED, Color.BLUE]]
    color: Color


class GraphPart(Contract[Graph]):
    extra: dict[str, Any]
    owner: Ref[Labels] | None
    seen_at: datetime | None


@pytest.mark.parametrize(
    ("model", "contract", "original"),
    [
        (Drawing, DrawingPart, STORED[0][1]),
        (Labels, LabelsPart, STORED[1][1]),
        (Graph, GraphPart, STORED[2][1]),
        (Event, EventPart, STORED[4][1]),
    ],
)
def test_same_projection(
    model: type[Model], contract: type[Contract[Any]], original: dict[str, Any]
) -> None:
    fields = {("_id" if n == "id" else "s" if n == "seen_at" else n) for n in contract.model_fields}

    def simple(document: dict[str, Any]) -> Any:
        data = decode(model, document)
        _repair(data, _repairs(contract))
        return contract.model_validate(data)

    rng = random.Random(1)
    valid = 0
    for _ in range(600):
        document = {k: v for k, v in altered(rng, original).items() if k in fields}
        if contract is EventPart and isinstance(document.get("at"), dict):
            document["at"].pop("y", None)
        expected = outcome(lambda d=document: simple(d))
        # `unknown`: here only the decoding matters, and not the check of the kind.
        found = outcome(lambda d=document: _load(model, contract, d, unknown=True))
        assert found == expected, document
        valid += issubclass(expected[0], Contract)
    assert valid > 100
