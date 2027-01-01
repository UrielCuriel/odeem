"""What adding to and removing from a list checks of the list and of its items."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from typing import Any, Literal, get_args, get_origin

from annotated_types import MaxLen, MinLen
from pydantic import TypeAdapter

from .errors import InvalidQueryError
from .fields import FieldRef
from .limits import Limits, flat_marks, limits_value, may_be_absent, restricts
from .meta import Step, is_union, metadata, relax, unwrap
from .model import Embedded

type ListOp = Literal["$push", "$addToSet", "$pullAll", "$pull"]
"""`$pullAll` is for `pull()`, and `$pull` for `pull_where()`."""

LIST_OPS = frozenset({"$push", "$addToSet", "$pullAll", "$pull"})
REMOVALS = frozenset({"$pullAll", "$pull"})
"""They create nothing where there is no list."""

type ListField[M, E] = (
    FieldRef[M, list[E]]
    | FieldRef[M, list[E] | None]
    | FieldRef[M, tuple[E, ...]]
    | FieldRef[M, tuple[E, ...] | None]
)
"""A field that holds a list of `E`, or a tuple of any length."""


@dataclass(frozen=True, slots=True)
class ListRules:
    """What the type of a list requires of its items and of itself."""

    container: type[list[Any]] | type[tuple[Any, ...]]
    item: TypeAdapter[Any]
    """Full validator of an item, constraints included."""
    operand: TypeAdapter[Any]
    """Only the type: an item that a newer constraint does not allow can still be removed."""
    least: int
    most: int | None
    other: bool
    """It has a rule about the whole list that MongoDB cannot check, such as a validator."""


@cache
def list_rules(model: type[Embedded], name: str) -> ListRules | None:
    """Rules of a field, or `None` if it is not a list that can change item by item."""
    least, most, other = 0, None, False
    tp: Any = metadata(model)[name].validation_type
    while True:
        base, marks = unwrap(tp)
        for mark in flat_marks(marks):
            if isinstance(mark, MinLen):
                least = max(least, mark.min_length)
            elif isinstance(mark, MaxLen):
                most = mark.max_length if most is None else min(most, mark.max_length)
            else:
                other |= restricts(mark)
        if not is_union(base):
            break
        inner = [option for option in get_args(base) if option is not type(None)]
        if len(inner) != 1:
            return None
        tp = inner[0]
    container, args = get_origin(base), get_args(base)
    if container is not list and not (container is tuple and args[1:] == (Ellipsis,)):
        return None
    return ListRules(
        container, TypeAdapter(args[0]), TypeAdapter(relax(args[0])), least, most, other
    )


def rules_of(ref: FieldRef[Any, Any], leaf: Step) -> ListRules:
    rules = list_rules(leaf.owners[0], leaf.field.name)
    if rules is None:
        raise InvalidQueryError(
            f"{ref}: only a list or a tuple[X, ...] can change item by item; assign the whole field"
        )
    return rules


def length_condition(
    ref: FieldRef[Any, Any],
    path: str,
    found: Iterable[Step],
    rules: ListRules,
    op: ListOp,
    value: Any,
    limits: Limits | None,
) -> dict[str, Any] | None:
    """Condition so that the list is still valid, or `None` if it needs none.

    `value` is the item as it is stored. `pull_where()` has none.
    """
    limits_value(ref, limits)
    if limits == "ignore":
        return None
    if rules.other:
        raise InvalidQueryError(
            f"{ref}: changing an item does not check every rule of the list; assign the whole "
            'list, or pass limits="ignore" if this is deliberate'
        )
    if limits is None:
        if op in REMOVALS:
            doubtful = rules.least > 0
        else:
            # A list that is not stored ends with one item.
            doubtful = rules.most is not None or (
                rules.least > 1 and any(may_be_absent(step) for step in found)
            )
        if not doubtful:
            return None
        if op == "$pull":
            raise _not_counted(ref)
        raise InvalidQueryError(
            f"{ref}: the change can take the list past the limits of its length; pass "
            'limits="check" to leave out the documents where it would, or limits="ignore"'
        )
    if rules.most is None and rules.least <= 0:
        return None
    if op == "$pull":
        raise _not_counted(ref)
    return {"$expr": _keeps_length(f"${path}", rules, op, value)}


def _not_counted(ref: FieldRef[Any, Any]) -> InvalidQueryError:
    return InvalidQueryError(
        f"{ref}: pull_where() cannot check how many items would be left; pass "
        'limits="ignore" if this is deliberate'
    )


def _keeps_length(stored: str, rules: ListRules, op: ListOp, value: Any) -> dict[str, Any]:
    # A value is never read as an expression.
    literal = {"$literal": value}
    size: Any
    if op == "$push":
        size = {"$add": [{"$size": stored}, 1]}
    elif op == "$addToSet":
        size = {"$add": [{"$size": stored}, {"$cond": [{"$in": [literal, stored]}, 0, 1]}]}
    else:
        size = {"$size": {"$filter": {"input": stored, "cond": {"$ne": ["$$this", literal]}}}}
    bounds: list[Any] = []
    if rules.least > 0:
        bounds.append({"$gte": ["$$size", rules.least]})
    if rules.most is not None:
        bounds.append({"$lte": ["$$size", rules.most]})
    # Without the field, there is nothing to remove, and adding stores one item.
    if op == "$pullAll" or (rules.least <= 1 and (rules.most is None or rules.most >= 1)):
        otherwise: Any = {"$eq": [{"$type": stored}, "missing"]}
    else:
        otherwise = False
    # `$cond` only evaluates the branch it takes. `$and` does not promise an order, and `$size`
    # fails with anything that is not a list.
    kept = {"$let": {"vars": {"size": size}, "in": {"$and": bounds}}}
    return {"$cond": [{"$isArray": stored}, kept, otherwise]}
