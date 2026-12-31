"""Validating stored values without decoding them gives the same as decoding everything."""

import random
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, Literal, Self
from uuid import UUID, uuid4

from bson import Decimal128, Int64, ObjectId
from odeem import (
    Attr,
    BsonName,
    Contract,
    Embedded,
    Generated,
    Id,
    Model,
    Ref,
    default,
    default_factory,
)
from odeem.codec import decode
from odeem.query import _entity, _load
from odeem.stored import as_stored, constant_defaults, only_known_validation
from pydantic import (
    AfterValidator,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class Color(Enum):
    RED = "red"


class Line(Embedded):
    sku: Attr[str]
    quantity: Attr[Annotated[int, Field(ge=0)]]
    price: Attr[float]
    kind: Attr[Literal["a", "b"]]


class Note(Embedded):
    text: Attr[str]
    tags: Attr[list[str]] = default_factory(list[str])
    line: Attr[Line | None] = default(None)


class Stamped(Embedded):
    name: Attr[str]
    token: Attr[UUID] = default_factory(uuid4)
    count: Attr[int] = default(0)
    tags: Attr[list[str]] = default_factory(list[str])
    price: Attr[float] = default(1.5)


class Validated(Embedded):
    model_config = ConfigDict(validate_default=True)
    a: Attr[int] = default(0)
    b: Attr[int] = Field(default=0, validate_default=False)


class Priced(Embedded):
    price: Attr[Decimal]
    lines: Attr[list[Line]]


class Renamed(Embedded):
    name: Attr[Annotated[str, BsonName("n")]]
    color: Attr[Literal[Color.RED]]


class Tree(Embedded):
    name: Attr[str]
    children: Attr[list[Tree]] = default_factory(list["Tree"])


class Order(Model, collection="orders"):
    id: Attr[Annotated[Id, Generated()]]
    lines: Attr[list[Line]]
    notes: Attr[list[Note]]
    main: Attr[Line | None]
    priced: Attr[Priced]
    renamed: Attr[dict[str, Renamed]]
    tree: Attr[Tree]
    ref: Attr[Ref[Order]]
    color: Attr[Color]
    anything: Attr[Any]
    created_at: Attr[datetime]


def stored() -> dict[str, Any]:
    line = {"sku": "s", "quantity": 1, "price": 1.5, "kind": "a"}
    return {
        "_id": ObjectId(),
        "lines": [dict(line), dict(line)],
        "notes": [{"text": "t", "tags": ["a"], "line": dict(line)}, {"text": "u"}],
        "main": dict(line),
        "priced": {"price": Decimal128("1.10"), "lines": [dict(line)]},
        "renamed": {"k": {"n": "x", "color": "red"}},
        "tree": {"name": "r", "children": [{"name": "c", "children": []}]},
        "ref": ObjectId(),
        "color": "red",
        "anything": {"a": [Decimal128("2")]},
        "created_at": NOW,
    }


def containers(value: Any) -> list[Any]:
    inner = value.values() if isinstance(value, dict) else value
    return [value, *(c for v in inner if isinstance(v, (dict, list)) for c in containers(v))]


VALUES: list[Any] = [
    None, True, 0, -1, Int64(3), 1.5, "", "7", b"x", NOW, ObjectId(), Decimal128("3"),
    Decimal128("1.5"), [], {}, ["a"], [Decimal128("1")], {"sku": "s"},
]  # fmt: skip


def altered(rng: random.Random) -> dict[str, Any]:
    document = stored()
    for _ in range(rng.choice([1, 1, 2, 3])):
        target = rng.choice([c for c in containers(document) if c])
        key = rng.choice(list(target) if isinstance(target, dict) else range(len(target)))
        match rng.choice(["replace", "remove", "unknown"]):
            case "replace":
                target[key] = rng.choice(VALUES)
            case "remove":
                del target[key]
            case _ if isinstance(target, dict):
                target["unknown"] = rng.choice(VALUES)
            case _:
                target.append(rng.choice(VALUES))
    return document


def outcome(read: Any) -> tuple[Any, ...]:
    missing: list[str] = []
    try:
        entity = read(missing)
    except ValueError as error:
        return (type(error), str(error))
    # `repr` too: equality does not tell 1 from 1.0 or True.
    return entity, repr(entity)


def test_the_result_is_the_same_whatever_is_stored() -> None:
    assert only_known_validation(Order)
    rng = random.Random(1)
    valid = 0
    for _ in range(3000):
        document = altered(rng)
        before = repr(document)
        found = outcome(lambda missing, d=document: _entity(Order, d, missing))
        expected = outcome(
            lambda missing, d=document: Order.model_validate(decode(Order, d, missing))
        )
        assert found == expected, document
        assert repr(document) == before
        valid += isinstance(found[0], Order)
    assert 500 < valid < 2500


def test_what_is_not_decoded() -> None:
    assert as_stored(list[Line]) == ()
    assert as_stored(Line | None) == ()
    assert as_stored(list[Line | Note]) == ()
    assert as_stored(Line | Stamped) is None
    assert as_stored(Line | Priced) is None
    # A document without these can be read again with the same result; without `token`, not.
    assert as_stored(list[Note]) == ()
    assert as_stored(list[Stamped]) == ("token",)
    assert constant_defaults(Stamped) == {"count", "tags", "price"}
    assert constant_defaults(Validated) == {"b"}
    for tp in (Priced, Renamed, Tree, Decimal, Any, dict[str, Line], Color):
        assert as_stored(tp) is None
    lazy = decode(Order, document := stored(), lazy=True)
    assert lazy["lines"] is document["lines"]


def test_a_user_validator_always_gets_decoded_values() -> None:
    seen: list[Any] = []

    def look(value: Any) -> Any:
        seen.append(value)
        return value

    class Watched(Model, collection="watched"):
        id: Attr[int]
        lines: Attr[Annotated[list[Line], BeforeValidator(look)]]

    class Checked(Model, collection="checked"):
        id: Attr[int]
        lines: Attr[list[Line]]

        @model_validator(mode="before")
        @classmethod
        def check(cls, data: Any) -> Any:
            seen.append(data["lines"])
            return data

    class After(Model, collection="after"):
        id: Attr[int]
        name: Attr[Annotated[str, AfterValidator(str.strip)]]

    class AfterMethod(Model, collection="after_method"):
        id: Attr[int]
        name: Attr[str]

        @field_validator("name")
        @classmethod
        def strip(cls, value: str) -> str:
            return value.strip()

    class Loose(Model, collection="open"):
        model_config = ConfigDict(extra="allow")
        id: Attr[int]

    class Built(Embedded):
        size: Attr[int]

        def __init__(self, **data: Any) -> None:
            seen.append(data)
            super().__init__(**data)

        @model_validator(mode="after")
        def ok(self) -> Self:
            return self

    line = {"sku": "s", "quantity": 1, "price": 1.5, "kind": "a"}
    for model in (Watched, Checked):
        assert not only_known_validation(model)
        _entity(model, {"_id": 1, "lines": [line | {"unknown": 1}]}, [])
    assert seen == [[line], [line]]
    assert not any(map(only_known_validation, (After, AfterMethod, Loose, Built)))


def test_a_contract_only_decodes_its_fields() -> None:
    class Summary(Contract[Order]):
        lines: list[Line]
        color: Color

    summary = _load(Order, Summary, {k: v for k, v in stored().items() if k in ("lines", "color")})
    assert summary.color is Color.RED and summary.lines[0].kind == "a"
