"""Metadata-driven BSON encoding, independent from JSON serialization."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from functools import cache
from typing import Any, Literal, get_args, get_origin
from uuid import UUID

import bson
from bson import Decimal128, Int64, ObjectId
from pydantic import BaseModel

from .context import CODEC
from .errors import InvalidValueError, UnsupportedBsonTypeError
from .meta import (
    KINDS,
    FieldMeta,
    ModelMeta,
    embedded_in,
    embedded_models,
    is_union,
    metadata,
    options,
    unwrap,
    variants_of,
)
from .model import Embedded
from .refs import Ref
from .stored import as_stored, constant_defaults, numbered

type Decoder = Callable[[Any, list[str]], Any]
"""Takes a stored value and the list where fields without one are recorded."""

_NOTHING: frozenset[str] = frozenset()

type _Field = tuple[str, str, Decoder, frozenset[type]]
"""Name, BSON name, decoder, and the stored types that do not need it."""

type _Members = dict[tuple[type, Any], Enum]
"""Enum members by the type and value they are stored with: `1 == True` in Python."""

# Stored and read as they are. Checked by exact type, before anything slower: most values are here.
_SCALARS = frozenset({type(None), bool, int, float, str, bytes, ObjectId, UUID, Int64, Decimal128})
# Decimal128 becomes Decimal when reading, and datetimes are adjusted only when writing.
_UNCHANGED = (_SCALARS - {Decimal128}) | {datetime}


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
    if type(value) in _SCALARS:
        return value
    if isinstance(value, Embedded):
        return {
            bson_name: item if type(item := getattr(value, name)) in _SCALARS else encode(item)
            for name, bson_name, _, _ in _decoders(type(value))
        }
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


def decode(
    model: type[Embedded],
    document: Mapping[str, Any],
    missing: list[str] | None = None,
    *,
    lazy: bool = False,
) -> dict[str, Any]:
    """Map BSON names and types back to the model's. Validation is a separate step.

    Unknown keys are ignored. Writes that would erase them look for them with `unknown_paths`.
    Fields the document lacks, at any depth, are added to `missing`: validating will fill them in.

    `lazy` leaves as they are the values that Pydantic can validate so, and does not add to
    `missing` the fields that are always filled in with the same. See `stored.py`.
    """
    missing = [] if missing is None else missing
    if lazy:
        return decode_fields(*_lazy_decoders(model), document, missing)
    return decode_fields(_decoders(model), _NOTHING, document, missing)


def decode_fields(
    decoders: tuple[_Field, ...],
    constant: frozenset[str],
    document: Mapping[str, Any],
    missing: list[str],
) -> dict[str, Any]:
    """The body of `decode()`, for the fields whose decoders are given.

    Those in `constant` are not added to `missing`.
    """
    result = {
        name: value if type(value := document[bson_name]) in unchanged else decoder(value, missing)
        for name, bson_name, decoder, unchanged in decoders
        if bson_name in document
    }
    if len(result) < len(decoders):
        missing += [n for n, _, _, _ in decoders if n not in result and n not in constant]
    return result


def validate_decoded[M: BaseModel](model: type[M], data: Mapping[str, Any]) -> M:
    """Validate what `decode()` returns, whose keys are the names of the fields.

    An alias is for data from outside. Looking for it here would miss the value, or find the one
    of another field with that name.
    """
    return model.model_validate(data, by_alias=False, by_name=True)


def _container(tp: Any) -> Any:
    """Type that describes the contents of a stored document or array."""
    base, _ = unwrap(tp)
    if is_union(base):
        # Unions of several embedded models are handled before getting here.
        members = options(base)
        base = next((a for a in members if embedded_in(a)), members[0])
        base, _ = unwrap(base)
    return base


@cache
def _decoders(model: type[Embedded], lazy: bool = False) -> tuple[_Field, ...]:
    """How to decode each field. Types are inspected here, not on every read."""
    fields = metadata(model).fields.values()
    return tuple(
        (
            f.name,
            f.bson_name,
            _decoder(f.validation_type, lazy),
            frozenset() if _enum_members(f.annotation) else _UNCHANGED,
        )
        for f in fields
    )


@cache
def _lazy_decoders(model: type[Embedded]) -> tuple[tuple[_Field, ...], frozenset[str]]:
    # Together, because this is looked up for every embedded document.
    return _decoders(model, lazy=True), constant_defaults(model)


def _enum_members(tp: Any) -> _Members:
    """Members inside `Literal[Color.RED]`, by stored value.

    Pydantic turns a value into its member for `Color`, but not for a `Literal` of it.
    """
    base, _ = unwrap(tp)
    options = [unwrap(o)[0] for o in get_args(base)] if is_union(base) else [base]
    values = [v for o in options if get_origin(o) is Literal for v in get_args(o)]
    plain = {(type(v), v) for v in values if not isinstance(v, Enum)}
    return {
        key: v
        for v in values
        if isinstance(v, Enum)
        and type(v.value) in _UNCHANGED
        # What the type also accepts as it is stays that way.
        and type(v.value) not in options
        and (key := (type(v.value), v.value)) not in plain
    }


def _member(members: _Members, value: Any) -> Any:
    kind = int if type(value) is Int64 else type(value)
    return members.get((kind, value), value)


def _decode_plain(value: Any, missing: list[str]) -> Any:
    """Decode a value whose type has nothing to say about how it is stored."""
    if isinstance(value, dict):
        return {k: _decode_plain(v, missing) for k, v in value.items()}
    if isinstance(value, list):
        return [v if type(v) in _UNCHANGED else _decode_plain(v, missing) for v in value]
    return value.to_decimal() if isinstance(value, Decimal128) else value


@cache
def decoders_for(model: type[Embedded], result: type[BaseModel]) -> tuple[_Field, ...]:
    """Only those of the fields that `result` has: the others are not even in a projection."""
    return tuple(d for d in _decoders(model) if d[0] in result.model_fields)


def _keep(optional: tuple[str, ...]) -> Decoder:
    if not optional:
        return lambda value, missing: value

    def keep(value: Any, missing: list[str]) -> Any:
        for item in value if isinstance(value, list) else (value,):
            if isinstance(item, dict):
                for name in optional:
                    if name not in item:
                        missing.append(name)
        return value

    return keep


def _keep_numbered(name: str, decoder: Decoder) -> Decoder:
    def keep(value: Any, missing: list[str]) -> Any:
        for item in value if isinstance(value, list) else (value,):
            if isinstance(item, dict) and type(item.get(name)) is bool:
                return decoder(value, missing)  # Pydantic would take `true` for 1.
        return value

    return keep


def _decoder(tp: Any, lazy: bool = False) -> Decoder:
    if lazy and (optional := as_stored(tp)) is not None:
        name = numbered(tp)
        return _keep(optional) if name is None else _keep_numbered(name, _decoder(tp))
    decoder = _decoder_of_contents(tp, lazy)
    if not (members := _enum_members(tp)):
        return decoder
    return lambda value, missing: (
        _member(members, value) if type(value) in _UNCHANGED else decoder(value, missing)
    )


def _decoder_of_contents(tp: Any, lazy: bool) -> Decoder:
    if (variants := variants_of(tp)) is not None:
        name, models = variants.bson_name, variants.models

        def variant(value: Any, missing: list[str]) -> Any:
            # The same as `variants.of()`, without the calls: it runs for every item of a list.
            if isinstance(value, dict) and type(kind := value.get(name)) in KINDS:
                model = models.get(kind)
                if model is not None:
                    return decode(model, value, missing, lazy=lazy)
            if isinstance(value, dict):
                if (model := variants.of(value)) is not None:
                    return decode(model, value, missing, lazy=lazy)
                if type(value.get(name)) is bool:
                    # Pydantic would take `true` for 1, and MongoDB does not.
                    value = {**value, name: None}
            # Validation will report what is wrong with it.
            return _decode_plain(value, missing)

        return variant
    base = _container(tp)
    origin, args = get_origin(base), get_args(base)
    if origin is Ref:
        # Resolved when decoding: the model may be the one being defined.
        return lambda value, missing: _decode_identity(args[0], value, missing)
    embedded = embedded_in(base) if origin is not dict else None
    fixed = origin is tuple and len(args) > 1 and args[1] is not Ellipsis
    positions = [_decoder(a, lazy) for a in args] if fixed else []
    item = _decoder(args[0], lazy) if args and not fixed else _decode_plain
    entry = _decoder(args[1], lazy) if len(args) == 2 else _decode_plain
    if embedded is None and not fixed and item is entry is _decode_plain:
        return _decode_plain

    def decoder(value: Any, missing: list[str]) -> Any:
        if isinstance(value, dict):
            if embedded is not None:
                return decode(embedded, value, missing, lazy=lazy)
            return {k: entry(v, missing) for k, v in value.items()}
        if isinstance(value, list):
            if fixed:
                return [d(v, missing) for d, v in zip(positions, value, strict=False)]
            return [item(v, missing) for v in value]
        return _decode_plain(value, missing)

    return decoder


def _decode_identity(model: type[Embedded], value: Any, missing: list[str]) -> Any:
    return next(d for name, _, d, _ in _decoders(model) if name == "id")(value, missing)


def _documents(
    tp: Any, value: Any, path: str = ""
) -> Iterator[tuple[str, ModelMeta | None, Mapping[str, Any]]]:
    """Every stored document that a model describes. `*` stands for an item or a key.

    The metadata is `None` for a document that is none of the variants of its union.
    """
    if not isinstance(value, (dict, list)) or not embedded_models(tp):
        return
    variants = variants_of(tp)
    base = _container(tp) if variants is None else None
    args = get_args(base)
    if isinstance(value, dict) and not args:
        model = base if variants is None else variants.of(value)
        meta = None if model is None else metadata(model)
        yield path, meta, value
        for field in meta.fields.values() if meta else ():
            if field.embedded_models and field.bson_name in value:
                name = f"{path}{field.bson_name}."
                yield from _documents(field.validation_type, value[field.bson_name], name)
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
        if meta is None or key not in meta.by_bson
    ]


def embeds_one(field: FieldMeta) -> bool:
    """`X`, `X | None` or `X | Y`, but not a list or a dict of them."""
    if field.variants is not None:
        return variants_of(field.validation_type) is not None
    return field.embedded is not None and _container(field.annotation) is field.embedded
