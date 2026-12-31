"""What an update must check so that it does not leave a document that cannot be read."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from functools import cache
from typing import Any, Literal, get_args, get_origin

from annotated_types import BaseMetadata, Ge, GroupedMetadata, Gt, Le, Lt
from pydantic import AllowInfNan, PlainSerializer, Strict, WrapSerializer
from pydantic.fields import FieldInfo

from .codec import encode
from .errors import InvalidQueryError
from .fields import FieldRef
from .meta import Step, is_union, metadata, unwrap
from .model import Embedded

type Limits = Literal["check", "ignore"]
"""What to do with a change that can take a number, or the length of a list, out of its limits."""

type _Bound = tuple[Literal["$gte", "$gt", "$lte", "$lt"], Any]


@dataclass(frozen=True, slots=True)
class _Rules:
    """What the type of a number requires of its value."""

    bounds: tuple[_Bound, ...]
    finite: bool
    other: bool
    """It has a rule that MongoDB cannot check, such as a validator."""


def _bound(mark: Any) -> _Bound | None:
    match mark:
        case Ge(ge=value):
            return "$gte", value
        case Gt(gt=value):
            return "$gt", value
        case Le(le=value):
            return "$lte", value
        case Lt(lt=value):
            return "$lt", value
        case _:
            return None


def flat_marks(marks: Iterable[Any]) -> Iterable[Any]:
    """Every mark of an `Annotated`, those inside `Field()` and in groups included."""
    for mark in marks:
        if isinstance(mark, FieldInfo):
            yield from flat_marks(mark.metadata)
        elif isinstance(mark, GroupedMetadata):
            yield from flat_marks(mark)
        else:
            yield mark


def restricts(mark: Any) -> bool:
    """Whether a mark can reject a value. Descriptions and the like do not limit it."""
    return not isinstance(mark, (Strict, PlainSerializer, WrapSerializer)) and (
        isinstance(mark, BaseMetadata) or hasattr(mark, "__get_pydantic_core_schema__")
    )


@cache
def _rules(model: type[Embedded], name: str) -> _Rules:
    bounds: list[_Bound] = []
    infinite: Any = model.model_config.get("allow_inf_nan")
    other = False
    tp: Any = metadata(model)[name].validation_type
    while True:
        base, marks = unwrap(tp)
        for mark in flat_marks(marks):
            if bound := _bound(mark):
                bounds.append(bound)
            elif isinstance(mark, AllowInfNan):
                infinite = mark.allow_inf_nan
            else:
                other |= restricts(mark)
        if not is_union(base):
            break
        inner = [option for option in get_args(base) if option is not type(None)]
        if len(inner) > 1:
            # Which of the types reads the sum decides its limits.
            other |= any(unwrap(option)[1] for option in inner)
            break
        tp = inner[0]
    if get_origin(base) is Literal or (isinstance(base, type) and issubclass(base, Enum)):
        other = True
    finite = not (base is not Decimal if infinite is None else infinite)
    return _Rules(tuple(bounds), finite and base in (Decimal, float), other)


def _meets(value: Any, bound: _Bound) -> bool:
    op, limit = bound
    # Exact: a Decimal is not compared with a float otherwise.
    value, limit = Decimal(value), Decimal(limit)
    if op == "$gte":
        return bool(value >= limit)
    if op == "$gt":
        return bool(value > limit)
    return bool(value <= limit if op == "$lte" else value < limit)


def _stays_within(bounds: tuple[_Bound, ...], value: Any, found: list[Step]) -> bool:
    """Whether adding `value` to a valid number always gives another."""
    towards = ("$lte", "$lt") if value > 0 else ("$gte", "$gt") if value < 0 else ()
    for op, _ in bounds:
        if op in towards:
            return False
    for step in found:
        if may_be_absent(step):
            # A field that is not stored starts from zero.
            return all(_meets(value, bound) for bound in bounds)
    return True


def limits_value(ref: FieldRef[Any, Any], limits: Any) -> None:
    if limits not in (None, "check", "ignore"):
        raise InvalidQueryError(f'{ref}: limits must be "check" or "ignore"')


def increment_condition(
    ref: FieldRef[Any, Any],
    path: str,
    found: list[Step],
    value: Any,
    limits: Limits | None,
) -> dict[str, Any] | None:
    """Condition so that the sum is still valid, or `None` if it needs none."""
    limits_value(ref, limits)
    if limits == "ignore":
        return None
    leaf = found[-1]
    rules = _rules(leaf.owners[0], leaf.field.name)
    if rules.other:
        raise InvalidQueryError(
            f"{ref}: an increment does not check every rule of the field; assign the value, or "
            'pass limits="ignore" if this is deliberate'
        )
    if limits is None:
        if not rules.bounds:
            return None
        if math.isfinite(value) and _stays_within(rules.bounds, value, found):
            return None
        raise InvalidQueryError(
            f"{ref}: the increment can go past the limits of the field; pass "
            'limits="check" to leave out the documents where it would, or limits="ignore"'
        )
    if not (rules.bounds or rules.finite):
        return None
    # The first one also leaves out NaN and null, which MongoDB sorts before any number.
    conditions: list[Any] = [{"$gt" if rules.finite else "$gte": ["$$sum", -math.inf]}]
    if rules.finite:
        conditions.append({"$lt": ["$$sum", math.inf]})
    conditions += [{op: ["$$sum", encode(limit)]} for op, limit in rules.bounds]
    # MongoDB calculates the same sum that `$inc` stores.
    total = {"$cond": [{"$isNumber": f"${path}"}, {"$add": [f"${path}", encode(value)]}, None]}
    return {"$expr": {"$let": {"vars": {"sum": total}, "in": {"$and": conditions}}}}


def may_be_absent(step: Step) -> bool:
    """Whether a valid document may not have the field."""
    if len(step.owners) == 1:
        return step.field.has_default
    return any(metadata(model)[step.field.name].has_default for model in step.owners)


def parent_conditions(written: list[list[Step]]) -> list[dict[str, Any]]:
    """Conditions so that writing inside an embedded model does not create an incomplete one."""
    for found in written:
        if any([may_be_absent(step) for step in found[:-1]]):
            break
    else:
        return []
    inside: dict[str, set[str]] = {}
    doubtful: dict[str, type[Embedded]] = {}
    for found in written:
        path = ""
        for step, following in zip(found, found[1:], strict=False):
            path += step.field.bson_name
            inside.setdefault(path, set()).add(following.field.bson_name)
            # With a union, the condition on its discriminator is enough.
            if step.field.embedded is not None and step.field.variants is None:
                if may_be_absent(step):
                    doubtful[path] = step.field.embedded
            path += "."
    return [
        {path: {"$type": "object"}}
        for path, model in doubtful.items()
        if not _complete(model, path, inside)
    ]


def _complete(model: type[Embedded], path: str, inside: Mapping[str, set[str]]) -> bool:
    """Whether what is written inside `path` has every required field."""
    for field in metadata(model).fields.values():
        if not field.required:
            continue
        if field.bson_name not in inside[path]:
            return False
        inner = f"{path}.{field.bson_name}"
        if inner in inside and (
            field.embedded is None or not _complete(field.embedded, inner, inside)
        ):
            return False
    return True
