"""Metadata-driven BSON encoding, independent from JSON serialization."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from functools import cache
from typing import TYPE_CHECKING, Any, get_args, get_origin
from uuid import UUID

import bson
from bson import Decimal128, Int64, ObjectId

from .context import CODEC
from .errors import InvalidValueError, UnsupportedBsonTypeError
from .meta import FieldMeta, ModelMeta, embedded_in, is_union, metadata, unwrap
from .refs import Ref

if TYPE_CHECKING:
    from .model import Embedded


def utc_ms(value: datetime) -> datetime:
    """Convert to UTC with the millisecond precision BSON stores."""
    if value.tzinfo is None:
        raise InvalidValueError("Datetimes must be timezone-aware")
    value = value.astimezone(UTC)
    return value - timedelta(microseconds=value.microsecond % 1000)


def _bytes(value: Any) -> bytes:
    return bson.encode({"v": value}, codec_options=CODEC)


_EXACT = frozenset({type(None), bool, int, str, bytes, ObjectId, UUID})


def same_bson(left: Any, right: Any) -> bool:
    """Compare as stored: Python would hide type changes (1 == 1.0 == True) and NaN != NaN."""
    # Equal values of these types are stored alike, so most comparisons can skip encoding.
    if type(left) is type(right) and type(left) in _EXACT:
        return bool(left == right)
    return _bytes(left) == _bytes(right)


def encode(value: Any) -> Any:
    from .model import Embedded

    if isinstance(value, Embedded):
        meta = metadata(type(value))
        return {f.bson_name: encode(getattr(value, f.name)) for f in meta.fields.values()}
    if isinstance(value, Ref):
        return encode(value.id)
    if isinstance(value, Enum):
        return encode(value.value)
    if value is None or isinstance(
        value, (bool, int, float, str, bytes, ObjectId, UUID, Decimal128, Int64)
    ):
        return value
    if isinstance(value, datetime):
        return utc_ms(value)
    if isinstance(value, Decimal):
        return Decimal128(value)
    if isinstance(value, Mapping):
        if not all(isinstance(k, str) for k in value):
            raise UnsupportedBsonTypeError("Document keys must be strings")
        return {k: encode(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        # A set has no order of its own; a stable one keeps equal sets equal once stored.
        return sorted((encode(v) for v in value), key=_bytes)
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    if isinstance(value, (date, re.Pattern)):
        raise UnsupportedBsonTypeError(f"{type(value).__name__} has no defined BSON encoding")
    raise UnsupportedBsonTypeError(f"No BSON encoding for type {type(value).__name__}")


def decode(model: type[Embedded], document: Mapping[str, Any]) -> dict[str, Any]:
    """Map BSON names and types back to the model's. Validation is a separate step.

    Unknown keys are ignored. Writes that would erase them look for them with `unknown_paths`.
    """
    meta = metadata(model)
    return {
        f.name: _decode_value(f.annotation, document[f.bson_name])
        for f in meta.fields.values()
        if f.bson_name in document
    }


def _container(tp: Any) -> Any:
    """Type that describes the contents of a stored document or array."""
    base, _ = unwrap(tp)
    if is_union(base):
        # `embedded_in` already guarantees a single embedded model per union.
        options = [a for a in get_args(base) if a is not type(None)]
        base = next((a for a in options if embedded_in(a)), options[0])
        base, _ = unwrap(base)
    return base


def _decode_value(tp: Any, value: Any) -> Any:
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if value is None or not isinstance(value, (dict, list)):
        return value
    base = _container(tp)
    if get_origin(base) is Ref:
        return _decode_value(metadata(get_args(base)[0])["id"].annotation, value)
    args = get_args(base)
    if isinstance(value, dict):
        target = embedded_in(base)
        if target is not None and get_origin(base) is not dict:
            return decode(target, value)
        inner = args[1] if len(args) == 2 else Any
        return {k: _decode_value(inner, v) for k, v in value.items()}
    if get_origin(base) is tuple and len(args) > 1 and args[1] is not Ellipsis:
        return [_decode_value(a, v) for a, v in zip(args, value, strict=False)]
    inner = args[0] if args else Any
    return [_decode_value(inner, v) for v in value]


def _documents(
    tp: Any, value: Any, path: str = ""
) -> Iterator[tuple[str, ModelMeta, Mapping[str, Any]]]:
    """Every stored document that a model describes. `*` stands for an item or a key."""
    if not isinstance(value, (dict, list)) or embedded_in(tp) is None:
        return
    base = _container(tp)
    args = get_args(base)
    if isinstance(value, dict) and not args:
        meta = metadata(base)
        yield path, meta, value
        for field in meta.fields.values():
            if field.embedded is not None and field.bson_name in value:
                name = f"{path}{field.bson_name}."
                yield from _documents(field.annotation, value[field.bson_name], name)
        return
    items = value.values() if isinstance(value, dict) else value
    if get_origin(base) is tuple and len(args) > 1 and args[1] is not Ellipsis:
        pairs = list(zip(args, items, strict=False))
    else:
        pairs = [(args[-1], item) for item in items] if args else []
    for item_tp, item in pairs:
        yield from _documents(item_tp, item, f"{path}*.")


def unknown_paths(tp: Any, value: Any) -> list[str]:
    """Paths in a stored value that its type does not declare."""
    return [
        path + key
        for path, meta, document in _documents(tp, value)
        for key in document
        if key not in meta.by_bson
    ]


def embeds_one(field: FieldMeta) -> bool:
    """`X` or `X | None`, but not a list or a dict of `X`."""
    return field.embedded is not None and _container(field.annotation) is field.embedded


@cache
def _embedded_fields(model: type[Embedded]) -> tuple[tuple[FieldMeta, bool], ...]:
    return tuple((f, embeds_one(f)) for f in metadata(model).fields.values() if f.embedded)


def uses_defaults(model: type[Embedded], document: Mapping[str, Any]) -> bool:
    """Whether reading the document fills in any field that it does not have.

    Runs on every read, so it avoids inspecting types again.
    """
    if not metadata(model).by_bson.keys() <= document.keys():
        return True
    for field, single in _embedded_fields(model):
        value = document[field.bson_name]
        if single and field.embedded is not None:
            if isinstance(value, dict) and uses_defaults(field.embedded, value):
                return True
        elif any(
            not meta.by_bson.keys() <= found.keys()
            for _, meta, found in _documents(field.annotation, value)
        ):
            return True
    return False
