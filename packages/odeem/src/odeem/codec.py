"""Metadata-driven BSON encoding, independent from JSON serialization."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from functools import cache
from itertools import repeat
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

type Decoder = Callable[[Any], Any]
type Check = Callable[[Any], bool]


def utc_ms(value: datetime) -> datetime:
    """Convert to UTC with the millisecond precision BSON stores."""
    if value.tzinfo is None:
        raise InvalidValueError("Datetimes must be timezone-aware")
    value = value.astimezone(UTC)
    return value - timedelta(microseconds=value.microsecond % 1000)


def _bytes(value: Any) -> bytes:
    return bson.encode({"v": value}, codec_options=CODEC)


def same_bson(left: Any, right: Any) -> bool:
    """Compare as stored: Python would hide type changes (1 == 1.0 == True) and NaN != NaN."""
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
    return {
        name: decoder(document[bson_name])
        for name, bson_name, decoder in _decoders(model)
        if bson_name in document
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


@cache
def _decoders(model: type[Embedded]) -> tuple[tuple[str, str, Decoder], ...]:
    """Name, BSON name and decoder of each field. Types are inspected here, not on every read."""
    fields = metadata(model).fields.values()
    return tuple((f.name, f.bson_name, _decoder(f.annotation)) for f in fields)


def _decode_plain(value: Any) -> Any:
    """Decode a value whose type has nothing to say about how it is stored."""
    if isinstance(value, dict):
        return {k: _decode_plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode_plain(v) for v in value]
    return value.to_decimal() if isinstance(value, Decimal128) else value


def _decoder(tp: Any) -> Decoder:
    base = _container(tp)
    origin, args = get_origin(base), get_args(base)
    if origin is Ref:
        # Resolved when decoding: the model may be the one being defined.
        return lambda value: _decode_identity(args[0], value)
    embedded = embedded_in(base) if origin is not dict else None
    fixed = origin is tuple and len(args) > 1 and args[1] is not Ellipsis
    positions = [_decoder(a) for a in args] if fixed else []
    item = _decoder(args[0]) if args and not fixed else _decode_plain
    entry = _decoder(args[1]) if len(args) == 2 else _decode_plain
    if embedded is None and not fixed and item is entry is _decode_plain:
        return _decode_plain

    def decoder(value: Any) -> Any:
        if isinstance(value, dict):
            if embedded is not None:
                return decode(embedded, value)
            return {k: entry(v) for k, v in value.items()}
        if isinstance(value, list):
            if fixed:
                return [d(v) for d, v in zip(positions, value, strict=False)]
            return [item(v) for v in value]
        return _decode_plain(value)

    return decoder


def _decode_identity(model: type[Embedded], value: Any) -> Any:
    return next(d for name, _, d in _decoders(model) if name == "id")(value)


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
def _default_checks(model: type[Embedded]) -> tuple[tuple[str, Check], ...]:
    fields = metadata(model).fields.values()
    return tuple((f.bson_name, c) for f in fields if (c := _default_check(f.annotation)))


def _default_check(tp: Any) -> Check | None:
    """Whether a stored value of this type lacks fields. `None` if it holds no embedded model."""
    if embedded_in(tp) is None:
        return None
    base = _container(tp)
    args = get_args(base)
    if not args:
        return lambda value: isinstance(value, dict) and uses_defaults(base, value)
    fixed = get_origin(base) is tuple and len(args) > 1 and args[1] is not Ellipsis
    checks = [_default_check(a) for a in (args if fixed else args[-1:])]

    def check(value: Any) -> bool:
        if not isinstance(value, (dict, list)):
            return False
        items = value.values() if isinstance(value, dict) else value
        pairs = zip(checks if fixed else repeat(checks[0]), items, strict=False)
        return any(item(v) for item, v in pairs if item)

    return check


def uses_defaults(model: type[Embedded], document: Mapping[str, Any]) -> bool:
    """Whether reading the document fills in any field that it does not have.

    Runs on every read, so types are inspected only once per model.
    """
    if not metadata(model).by_bson.keys() <= document.keys():
        return True
    return any(check(document[name]) for name, check in _default_checks(model))
