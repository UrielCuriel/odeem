"""Metadata-driven BSON encoding, independent from JSON serialization."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any, get_args, get_origin
from uuid import UUID

from bson import Decimal128, Int64, ObjectId

from .errors import InvalidValueError, UnsupportedBsonTypeError
from .meta import embedded_in, is_union, metadata, unwrap

if TYPE_CHECKING:
    from .model import Embedded


def utc_ms(value: datetime) -> datetime:
    """Convert to UTC with the millisecond precision BSON stores."""
    if value.tzinfo is None:
        raise InvalidValueError("Datetimes must be timezone-aware")
    value = value.astimezone(UTC)
    return value - timedelta(microseconds=value.microsecond % 1000)


def encode(value: Any) -> Any:
    from .model import Embedded

    if isinstance(value, Embedded):
        meta = metadata(type(value))
        return {f.bson_name: encode(getattr(value, f.name)) for f in meta.fields.values()}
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
    if isinstance(value, (list, tuple, set, frozenset)):
        return [encode(v) for v in value]
    if isinstance(value, (date, re.Pattern)):
        raise UnsupportedBsonTypeError(f"{type(value).__name__} has no defined BSON encoding")
    raise UnsupportedBsonTypeError(f"No BSON encoding for type {type(value).__name__}")


def decode(model: type[Embedded], document: Mapping[str, Any]) -> dict[str, Any]:
    """Map BSON names and types back to the model's. Validation is a separate step.

    Unknown keys are ignored. They are not lost, because there is no `replace()`.
    """
    meta = metadata(model)
    return {
        f.name: _decode_value(f.annotation, document[f.bson_name])
        for f in meta.fields.values()
        if f.bson_name in document
    }


def _decode_value(tp: Any, value: Any) -> Any:
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if value is None or not isinstance(value, (dict, list)):
        return value
    base, _ = unwrap(tp)
    if is_union(base):
        # `embedded_in` already guarantees a single embedded model per union.
        options = [a for a in get_args(base) if a is not type(None)]
        base = next((a for a in options if embedded_in(a)), options[0])
        base, _ = unwrap(base)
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
