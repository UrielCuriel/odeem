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
from .meta import is_union, metadata, unwrap
from .model import Embedded
from .refs import Ref

_AS_STORED = frozenset({type(None), bool, int, float, str, bytes, datetime, ObjectId, UUID})
_CONTAINERS = frozenset({list, dict, set, frozenset, tuple})
_ID = unwrap(Id)[1]


@cache
def only_known_validation(model: type[Embedded]) -> bool:
    """Whether nothing the user wrote could see the values before Pydantic validates them.

    A validator could notice unknown keys or BSON types, so its model is always decoded.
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
        return issubclass(base, Enum)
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
    return isinstance(mark, (BaseMetadata, Marker)) or mark in _ID


def as_stored(tp: Any, seen: tuple[type, ...] = ()) -> tuple[str, ...] | None:
    """`None` if values of the type have to be decoded.

    Otherwise, the fields that each embedded document may lack. Only for models with
    `only_known_validation()`.
    """
    base, _ = unwrap(tp)
    if get_origin(base) is list:
        return as_stored(get_args(base)[0], seen)
    if is_union(base):
        found = [as_stored(a, seen) for a in get_args(base) if a is not type(None)]
        return found[0] if len(found) == 1 else None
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
    if any(as_stored(f.annotation, (*seen, base)) != () for f in fields):
        return None
    return tuple(f.name for f in fields if not f.required)
