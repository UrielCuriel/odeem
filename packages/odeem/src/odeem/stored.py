"""Which stored values Pydantic can validate without decoding them first.

It is an optimization of reads: for a list of embedded models, copying every document only to
validate it takes as long as validating it. The result is the same as decoding everything.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum
from functools import cache
from typing import Any, Literal, get_args, get_origin
from uuid import UUID

from annotated_types import BaseMetadata
from bson import ObjectId
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from .fields import Id, Marker
from .meta import discriminators, is_union, metadata, options, unwrap
from .model import Embedded
from .refs import Ref

_AS_STORED = frozenset({type(None), bool, int, float, str, bytes, datetime, ObjectId, UUID})
_CONTAINERS = frozenset({list, dict, set, frozenset, tuple})
_ID = unwrap(Id)[1]


@cache
def only_known_validation(model: type[Embedded]) -> bool:
    """Whether nothing the user wrote could see the values before Pydantic validates them.

    A validator could notice unknown keys or BSON types, so its model is always decoded. An
    `AfterValidator` could not, but it could give something else every time, and what it made of
    a document that lacks fields would then look like a change. See `constant_defaults()`.
    """
    return _known(model, set())


def _known(tp: Any, seen: set[type]) -> bool:
    base, marks = unwrap(tp)
    if not all(_known_mark(m) for m in marks):
        return False
    origin, args = get_origin(base), get_args(base)
    if origin in _CONTAINERS or is_union(base):
        return all(a is Ellipsis or _known(a, seen) for a in args)
    if origin in (Ref, Literal) or base is Any or base in _AS_STORED or base is Decimal:
        return True
    if not isinstance(base, type):
        return False
    if not issubclass(base, Embedded):
        return issubclass(base, Enum) and not _has_schema(base)
    if base in seen:
        return True
    seen.add(base)
    meta = metadata(base)
    return (
        not meta.model_validators
        and base.model_config.get("extra") == "forbid"
        and all(getattr(base, n) is getattr(BaseModel, n) for n in ("__init__", "__new__"))
        and _function(base.__get_pydantic_core_schema__) is _SCHEMA
        and all(
            not f.method_validators and _known(f.validation_type, seen)
            for f in meta.fields.values()
        )
    )


def _function(method: Any) -> Any:
    return getattr(method, "__func__", None)


_SCHEMA = _function(BaseModel.__get_pydantic_core_schema__)


def _known_mark(mark: Any) -> bool:
    if isinstance(mark, FieldInfo):  # Field(ge=0) inside Annotated
        return all(_known_mark(m) for m in mark.metadata)
    return (isinstance(mark, (BaseMetadata, Marker)) and not _has_schema(mark)) or mark in _ID


def _has_schema(source: Any) -> bool:
    """Whether it tells Pydantic how to validate, which can be with any function."""
    return hasattr(source, "__get_pydantic_core_schema__")


def as_stored(tp: Any, seen: tuple[type, ...] = ()) -> tuple[str, ...] | None:
    """`None` if values of the type have to be decoded.

    Otherwise, the fields that each embedded document may lack, leaving out those with
    `constant_defaults()`. Only for models with `only_known_validation()`.
    """
    base, _ = unwrap(tp)
    if get_origin(base) is list:
        return as_stored(get_args(base)[0], seen)
    if is_union(base):
        found = [as_stored(a, seen) for a in get_args(base) if a is not type(None)]
        if len(found) == 1:
            return found[0]
        if seen and numbered(tp):
            return None  # Pydantic would take a stored `true` for 1. Outside, the decoder looks.
        # Pydantic picks the variant. Which fields may be missing would depend on it.
        return () if all(f == () for f in found) else None
    if base in _AS_STORED:
        return ()
    if get_origin(base) is Literal:
        # Pydantic would not turn a stored value into the member of an enum.
        return None if any(isinstance(v, Enum) for v in get_args(base)) else ()
    if not (isinstance(base, type) and issubclass(base, Embedded)) or base in seen:
        return None
    fields = metadata(base).fields.values()
    if any(f.bson_name != f.name for f in fields):
        return None
    if any(as_stored(f.validation_type, (*seen, base)) != () for f in fields):
        return None
    constant = constant_defaults(base)
    return tuple(f.name for f in fields if not f.required and f.name not in constant)


def numbered(tp: Any) -> str | None:
    """Field that tells apart the variants of a union, or of a list of them, if it has numbers."""
    base, _ = unwrap(tp)
    if get_origin(base) is list:
        return numbered(get_args(base)[0])
    models = [unwrap(option)[0] for option in options(base)] if is_union(base) else []
    for name in discriminators(tp):
        if any(type(k) is int for m in models for k in get_args(metadata(m)[name].annotation)):
            return str(name)
    return None


@cache
def constant_defaults(model: type[Embedded]) -> frozenset[str]:
    """Fields whose default is the same every time.

    What a document without them was read as can be computed again when it is saved. A factory
    such as `uuid4` would give something else, which would look like a change. So could a
    default that is validated, because an enum may look its members up with a function.

    It only says so for a model with `only_known_validation()`: a validator could change them.
    """
    by_config = model.model_config.get("validate_default", False)
    return frozenset(
        n
        for n, info in model.model_fields.items()
        if not (by_config if info.validate_default is None else info.validate_default)
        and _is_constant(info)
    )


def _is_constant(info: FieldInfo) -> bool:
    if (factory := info.default_factory) is not None:
        return (get_origin(factory) or factory) in _CONTAINERS
    default = info.default
    return type(default) in _AS_STORED or isinstance(default, (Decimal, Enum))
