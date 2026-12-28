"""Cursor pagination: a total order, and the filter that continues after a document."""

from __future__ import annotations

import base64
import binascii
import hashlib
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from itertools import groupby
from types import NoneType
from typing import Any, Literal, get_args, get_origin

import bson
from bson import Decimal128, Int64, ObjectId
from bson.errors import BSONError

from .codec import embeds_one
from .context import CODEC
from .errors import InvalidCursorError, InvalidQueryError
from .fields import FieldRef, Order
from .meta import is_union, metadata, resolve, steps, unwrap
from .model import Model
from .refs import Ref

type Document = dict[str, Any]

_NUMBERS = (int, float, Decimal, Int64, Decimal128)
_SCALARS = (*_NUMBERS, NoneType, bool, str, bytes, datetime, ObjectId, uuid.UUID)


@dataclass(frozen=True, slots=True)
class Page[R]:
    """Page of results, from `Find.page()`."""

    items: list[R]
    next: str | None
    """Cursor of the next page, or `None` on the last one.

    It is opaque but not secret: it contains the values of the sort fields.
    """


@dataclass(frozen=True, slots=True)
class SortKey:
    path: str
    direction: int
    has_nan: bool


def sort_keys(model: type[Model], order: Sequence[Order[Any]]) -> tuple[SortKey, ...]:
    """The requested order made total, with the identity as the last key."""
    keys: list[SortKey] = []
    for item in order:
        key = _sort_key(item.field, item.direction)
        if any(key.path == k.path for k in keys):
            raise InvalidQueryError(f"{item.field} is repeated in the sort order")
        keys.append(key)
        if key.path == "_id":
            return tuple(keys)
    # Same direction as the previous key, so that one compound index covers the order.
    identity: FieldRef[Any, Any] = FieldRef(model, ("id",))
    return (*keys, _sort_key(identity, keys[-1].direction if keys else 1))


def _sort_key(ref: FieldRef[Any, Any], direction: int) -> SortKey:
    fields = [step.field for step in steps(ref)]
    for position, field in enumerate(fields):
        if field.internal:
            raise InvalidQueryError(f"{ref} is internal, and a cursor would reveal its value")
        if position == len(fields) - 1:
            break
        if not embeds_one(field):
            raise InvalidQueryError(f"{ref}: page() cannot sort by a value inside a list")
        if field.variants is not None:
            # Another variant may store values of another type under the same name.
            raise InvalidQueryError(f"{ref}: page() cannot sort by a value inside a union")
    leaf, path = resolve(ref)
    kinds = _kinds(leaf.annotation)
    numeric = bool(kinds) and all(k is not bool and issubclass(k, _NUMBERS) for k in kinds)
    # MongoDB compares values of a single type; others would be skipped without notice.
    if not numeric and (len(kinds) != 1 or not issubclass(next(iter(kinds)), _SCALARS)):
        raise InvalidQueryError(f"{ref}: page() needs sort fields with a single scalar type")
    # An integer identity cannot be NaN, and looking for it would spoil the index plan.
    has_nan = numeric and (path != "_id" or kinds != {int})
    return SortKey(path, direction, has_nan)


def _kinds(tp: Any) -> set[type]:
    """Types of the stored values, leaving out `None`."""
    base, _ = unwrap(tp)
    if is_union(base):
        return {k for option in get_args(base) for k in _kinds(option)}
    if get_origin(base) is Ref:
        return _kinds(metadata(get_args(base)[0])["id"].annotation)
    if get_origin(base) is Literal:
        return {k for value in get_args(base) for k in _kinds(type(value))}
    if isinstance(base, type) and issubclass(base, Enum):
        return {type(member.value) for member in base}
    if base is None or base is NoneType:
        return set()
    return {base if isinstance(base, type) else object}


# --------------------------------------------------------------------------- continuation


def continue_after(
    keys: Sequence[SortKey], values: Sequence[Any], base: Document
) -> list[Document]:
    """Filters for the documents of `base` that come after `values`, in order.

    Every result of a filter precedes those of the next one, so the later ones are only needed
    when a page is not full. A single `$or` would be simpler, but an equality with null inside
    it prevents MongoDB from merging the branches in index order: it would sort all the rest.
    """
    ranges: list[_Range] = []
    for position in reversed(range(len(keys))):
        equal = [
            _Range({k.path: {"$eq": v}}, v is not None)
            for k, v in zip(keys[:position], values[:position], strict=True)
        ]
        for item in _beyond(keys[position], values[position]):
            # `base` goes in every branch: outside `$or` it would not narrow the index scan.
            parts = [*([base] if base else []), *(e.filter for e in equal), item.filter]
            merged = parts[0] if len(parts) == 1 else {"$and": parts}
            ranges.append(_Range(merged, item.mergeable and all(e.mergeable for e in equal)))

    filters: list[Document] = []
    for mergeable, group in groupby(ranges, key=lambda r: r.mergeable):
        found = [r.filter for r in group]
        filters += [{"$or": found}] if mergeable and len(found) > 1 else found
    return filters


def _is_nan(value: Any) -> bool:
    if isinstance(value, Decimal128):
        return value.to_decimal().is_nan()
    return isinstance(value, float) and math.isnan(value)


@dataclass(frozen=True, slots=True)
class _Range:
    filter: Document
    mergeable: bool
    """Whether it is one interval of the index. Null is two: null and undefined."""


def _beyond(key: SortKey, value: Any) -> list[_Range]:
    """Ranges that follow the value of a single key, in order.

    MongoDB sorts missing and null first, then NaN, then the rest, but `$gt` and `$lt` only
    match values of the same type, and never NaN.
    """
    path = key.path
    if key.direction > 0:
        if value is None:
            return [_Range({path: {"$ne": None}}, False)]
        if _is_nan(value):
            return [_Range({path: {"$gte": -math.inf}}, True)]
        return [_Range({path: {"$gt": value}}, True)]
    if value is None:
        return []
    below: list[_Range] = []
    if not _is_nan(value):
        below.append(_Range({path: {"$lt": value}}, True))
        if key.has_nan:
            # For an identity, MongoDB would prefer the index on _id, in another order.
            below.append(_Range({path: {"$eq": math.nan}}, path != "_id"))
    if path != "_id":
        below.append(_Range({path: {"$eq": None}}, False))
    return below


# --------------------------------------------------------------------------- cursors


def _fingerprint(collection: str, keys: Sequence[SortKey]) -> str:
    text = repr((collection, [(k.path, k.direction) for k in keys]))
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def encode_cursor(collection: str, keys: Sequence[SortKey], document: Mapping[str, Any]) -> str:
    # Stored values and not those of the entity, which may come from a default.
    values = [_stored(document, key.path) for key in keys]
    data = bson.encode({"o": _fingerprint(collection, keys), "v": values}, codec_options=CODEC)
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def decode_cursor(collection: str, keys: Sequence[SortKey], cursor: str) -> list[Any]:
    """Read a cursor that may come from a client. Its values never act as operators."""
    try:
        raw = base64.b64decode(
            cursor.encode("ascii") + b"=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        )
        data = bson.decode(raw, codec_options=CODEC)
    except UnicodeEncodeError, binascii.Error, BSONError:
        raise InvalidCursorError("The cursor is not valid") from None
    values = data.get("v")
    if data.get("o") != _fingerprint(collection, keys):
        raise InvalidCursorError("The cursor belongs to a query with another sort order")
    if (
        not isinstance(values, list)
        or len(values) != len(keys)
        or not all(isinstance(v, _SCALARS) for v in values)
        or values[-1] is None
    ):
        raise InvalidCursorError("The cursor is not valid")
    return values


def _stored(document: Mapping[str, Any], path: str) -> Any:
    value: Any = document
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


# --------------------------------------------------------------------------- projection


def _covers(outer: str, inner: str) -> bool:
    return inner == outer or inner.startswith(f"{outer}.")


def widen(projection: Document, keys: Sequence[SortKey]) -> Document:
    """Also ask for the sort fields, which the cursor needs."""
    wide = {path: 1 for path, included in projection.items() if included}
    for key in keys:
        if not any(_covers(path, key.path) for path in wide):
            wide[key.path] = 1
    return wide


def narrow(document: Document, projection: Document, keys: Sequence[SortKey]) -> Document:
    """Remove from the document what only `widen()` asked for."""
    wanted = [path for path, included in projection.items() if included]
    result = document
    for key in keys:
        if any(_covers(path, key.path) for path in wanted):
            continue
        parts = key.path.split(".")
        for size in range(1, len(parts) + 1):
            if not any(_covers(".".join(parts[:size]), path) for path in wanted):
                result = _without(result, parts[:size])
                break
    return result


def _without(document: Document, parts: Sequence[str]) -> Document:
    head, *rest = parts
    if head not in document:
        return document
    if not rest:
        return {k: v for k, v in document.items() if k != head}
    child = document[head]
    return {**document, head: _without(child, rest)} if isinstance(child, dict) else document
