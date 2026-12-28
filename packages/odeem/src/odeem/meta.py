"""Public metadata, resolved from the class with no connection or registry."""

from __future__ import annotations

import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
)

from annotated_types import BaseMetadata, GroupedMetadata
from pydantic import TypeAdapter
from pydantic.fields import FieldInfo

from .errors import InvalidModelError, InvalidQueryError
from .fields import (
    Attr,
    BsonName,
    CreatedAt,
    FieldRef,
    Generated,
    Internal,
    Marker,
    Revision,
    UniqueIndex,
    UpdatedAt,
)
from .refs import Ref

if TYPE_CHECKING:
    from .model import Embedded, Model

DESCRIPTION_FORMAT = 1
"""Version of the `describe()` format."""

type Managed = Literal["generated", "created_at", "updated_at", "revision"]
_MANAGED: dict[type[Marker], Managed] = {
    Generated: "generated",
    CreatedAt: "created_at",
    UpdatedAt: "updated_at",
    Revision: "revision",
}


def unwrap(tp: Any) -> tuple[Any, tuple[Any, ...]]:
    """Strip `Attr`, `Annotated` and `type` aliases; return the base type and metadata."""
    metadata: tuple[Any, ...] = ()
    while True:
        origin = get_origin(tp)
        if origin is Attr:
            tp = get_args(tp)[0]
        elif origin is Annotated:
            tp, *extra = get_args(tp)
            metadata = (*extra, *metadata)
        elif isinstance(tp, TypeAliasType):
            tp = tp.__value__
        else:
            return tp, metadata


def annotate(tp: Any, metadata: tuple[Any, ...]) -> Any:
    return Annotated[(tp, *metadata)] if metadata else tp


def is_union(tp: Any) -> bool:
    return get_origin(tp) in (Union, types.UnionType)


def is_nullable(tp: Any) -> bool:
    return is_union(tp) and type(None) in get_args(tp)


def embedded_in(tp: Any) -> type[Embedded] | None:
    """Embedded model inside `X`, `X | None`, `list[X]`, `dict[str, X]`, etc."""
    from .model import Embedded

    base, _ = unwrap(tp)
    if isinstance(base, type) and issubclass(base, Embedded):
        return base
    if get_origin(base) is Ref:
        return None  # Only the identity is stored, not the model.
    found = {m for arg in get_args(base) if arg is not type(None) if (m := embedded_in(arg))}
    if len(found) > 1:
        raise InvalidModelError("Unions of several embedded models are not supported yet")
    return found.pop() if found else None


def referenced_in(tp: Any) -> type[Model] | None:
    """Model that `Ref[X]`, `Ref[X] | None`, `list[Ref[X]]`, etc. points to."""
    base, _ = unwrap(tp)
    if get_origin(base) is Ref:
        target: type[Model] = get_args(base)[0]
        return target
    found = {m for arg in get_args(base) if (m := referenced_in(arg))}
    if len(found) > 1:
        raise InvalidModelError("References to several models in a field are not supported")
    return found.pop() if found else None


@dataclass(frozen=True, slots=True)
class FieldMeta:
    """Descriptor of a model field. See `metadata()`."""

    name: str
    bson_name: str
    annotation: Any
    """Base type, without `Attr` or outer metadata."""
    metadata: tuple[Any, ...]
    """Everything declared in `Annotated`: constraints, validators and markers."""
    required: bool
    nullable: bool
    internal: bool
    managed: Managed | None
    unique: bool
    has_default: bool
    embedded: type[Embedded] | None
    references: type[Model] | None
    method_validators: tuple[str, ...]
    """The model's `@field_validator`s that apply to the field."""

    @property
    def markers(self) -> tuple[Marker, ...]:
        """Odeem's markers, such as `Internal()`."""
        return tuple(m for m in self.metadata if isinstance(m, Marker))

    @property
    def constraints(self) -> tuple[Any, ...]:
        """What `Annotated` declares besides Odeem's markers."""
        return tuple(m for m in self.metadata if not isinstance(m, Marker))

    @property
    def validation_type(self) -> Any:
        """Type with its constraints, as Pydantic validates it."""
        return annotate(self.annotation, self.constraints)


@dataclass(frozen=True, slots=True)
class ModelMeta:
    """Descriptor of a model. See `metadata()`."""

    model: type[Embedded]
    collection: str | None
    fields: Mapping[str, FieldMeta]
    model_validators: tuple[str, ...]
    by_bson: Mapping[str, FieldMeta] = field(repr=False)

    def __getitem__(self, name: str) -> FieldMeta:
        try:
            return self.fields[name]
        except KeyError:
            raise InvalidQueryError(f"{self.model.__name__} has no field {name!r}") from None

    def resolve(self, path: str) -> tuple[FieldMeta, str]:
        """Metadata and BSON path of a text path such as `"author.name"`."""
        return resolve(FieldRef(self.model, tuple(path.split("."))))

    def describe(self) -> dict[str, Any]:
        """JSON-serializable view, without default values or code."""
        return {
            "format": DESCRIPTION_FORMAT,
            "model": self.model.__name__,
            "collection": self.collection,
            "fields": [
                {
                    "name": f.name,
                    "bson_name": f.bson_name,
                    "type": getattr(f.annotation, "__name__", None) or str(f.annotation)
                    if not get_args(f.annotation)
                    else str(f.annotation),
                    "required": f.required,
                    "has_default": f.has_default,
                    "embedded": f.embedded.__name__ if f.embedded else None,
                    "references": f.references.__name__ if f.references else None,
                    "nullable": f.nullable,
                    "internal": f.internal,
                    "managed": f.managed,
                    "unique": f.unique,
                }
                for f in self.fields.values()
            ],
        }


@cache
def metadata(model: type[Embedded]) -> ModelMeta:
    """Immutable descriptor of the model. Pure: no IO and no context."""
    if not model.__pydantic_complete__ and not model.model_rebuild(raise_errors=False):
        raise InvalidModelError(
            f"{model.__name__} uses undefined types; define them and call model_rebuild()"
        )
    # `__pydantic_decorators__` is documented on BaseModel, although its type is internal.
    decorators = model.__pydantic_decorators__
    fields: dict[str, FieldMeta] = {}
    by_bson: dict[str, FieldMeta] = {}
    for name, info in model.model_fields.items():
        meta = _field(model, name, info, decorators.field_validators)
        if other := by_bson.get(meta.bson_name):
            raise InvalidModelError(
                f"{model.__name__}: {other.name!r} and {name!r} "
                f"use the BSON name {meta.bson_name!r}"
            )
        fields[name] = by_bson[meta.bson_name] = meta
    if sum(f.managed == "revision" for f in fields.values()) > 1:
        raise InvalidModelError(f"{model.__name__}: only one field can be the revision")
    return ModelMeta(
        model=model,
        collection=getattr(model, "__odeem_collection__", None),
        fields=types.MappingProxyType(fields),
        model_validators=tuple(decorators.model_validators),
        by_bson=types.MappingProxyType(by_bson),
    )


def _field(model: type[Embedded], name: str, info: FieldInfo, validators: Any) -> FieldMeta:
    from .model import Model

    where = f"{model.__name__}.{name}"
    base, inner = unwrap(info.annotation)
    meta = (*inner, *info.metadata)
    markers = [m for m in meta if isinstance(m, Marker)]
    if any(_nested_marker(arg) for arg in get_args(base)):
        raise InvalidModelError(f"{where}: markers belong to the field, not inside its type")
    if any(isinstance(m, FieldInfo) and _field_only(m) for m in inner):
        raise InvalidModelError(
            f"{where}: Field() inside Attr only accepts constraints and a description; use "
            "default() for the default value and BsonName() for the MongoDB name"
        )
    managed: list[Managed] = [_MANAGED[type(m)] for m in markers if type(m) in _MANAGED]
    if len(managed) > 1:
        raise InvalidModelError(f"{where}: more than one managed rule")
    if managed == ["revision"] and base is not int:
        raise InvalidModelError(f"{where}: a revision must be an int")
    if managed and managed[0] in ("created_at", "updated_at") and base is not datetime:
        raise InvalidModelError(f"{where}: a managed date must be a datetime")
    if managed and not issubclass(model, Model):
        raise InvalidModelError(f"{where}: managed values are only supported on a Model")
    names = [m.name for m in markers if isinstance(m, BsonName)]
    if names and (not names[0] or names[0].startswith("$") or "." in names[0]):
        raise InvalidModelError(f"{where}: invalid BSON name")
    identity = issubclass(model, Model) and name == "id"
    if identity and names:
        raise InvalidModelError(f"{where}: the identity is always stored as _id")
    return FieldMeta(
        name=name,
        bson_name="_id" if identity else names[0] if names else name,
        annotation=base,
        metadata=meta,
        required=info.is_required(),
        nullable=is_nullable(base),
        internal=any(isinstance(m, Internal) for m in markers),
        managed=managed[0] if managed else None,
        unique=any(isinstance(m, UniqueIndex) for m in markers),
        has_default=not info.is_required(),
        embedded=embedded_in(base),
        references=referenced_in(base),
        method_validators=tuple(
            key for key, d in validators.items() if name in d.info.fields or "*" in d.info.fields
        ),
    )


def _field_only(info: FieldInfo) -> bool:
    """Options Pydantic would ignore when they are placed inside `Attr`."""
    return not info.is_required() or any(
        (info.alias, info.validation_alias, info.serialization_alias, info.exclude)
    )


def _nested_marker(tp: Any) -> bool:
    base, meta = unwrap(tp)
    return any(isinstance(m, Marker) for m in meta) or any(
        _nested_marker(a) for a in get_args(base)
    )


# --------------------------------------------------------------------------- paths and types


def resolve(ref: FieldRef[Any, Any]) -> tuple[FieldMeta, str]:
    """Metadata of the leaf and its full BSON path."""
    model: type[Embedded] | None = ref.model
    parts: list[str] = []
    leaf: FieldMeta | None = None
    for name in ref.path:
        if model is None:
            raise InvalidQueryError(f"{ref}: {name!r} is not inside an embedded model")
        leaf = metadata(model)[name]
        parts.append(leaf.bson_name)
        model = leaf.embedded
    assert leaf is not None
    return leaf, ".".join(parts)


def check_nested(outer: FieldRef[Any, Any], inner: FieldRef[Any, Any]) -> None:
    leaf, _ = resolve(outer)
    if leaf.embedded is None or not issubclass(leaf.embedded, inner.model):
        raise InvalidQueryError(f"{outer} does not contain {inner.model.__name__}")


def _relax(tp: Any) -> Any:
    """Drop value constraints and keep what defines the type."""
    base, meta = unwrap(tp)
    if is_union(base):
        base = Union[tuple(_relax(a) for a in get_args(base))]  # noqa: UP007 - dynamic union
    keep = tuple(
        m
        for m in meta
        if hasattr(m, "__get_pydantic_core_schema__")
        and not isinstance(m, (Marker, BaseMetadata, GroupedMetadata, FieldInfo))
        and type(m).__module__ != "pydantic.functional_validators"
    )
    return annotate(base, keep)


@cache
def write_adapter(model: type[Embedded], name: str) -> TypeAdapter[Any]:
    """Full validator of the field, constraints included."""
    return TypeAdapter(metadata(model)[name].validation_type)


def operand_type(model: type[Embedded], name: str, item: bool = False) -> Any:
    """Type of the values compared with the field, or with the items of a list, unconstrained."""
    tp = metadata(model)[name].validation_type
    if item:
        base, _ = unwrap(tp)
        args = [a for a in get_args(base) if a is not type(None)]
        if is_union(base) and len(args) == 1:
            base, _ = unwrap(args[0])
        if get_origin(base) is not list:
            raise InvalidQueryError(f"{model.__name__}.{name} is not a list")
        tp = get_args(base)[0]
    return _relax(tp)


@cache
def query_adapter(model: type[Embedded], name: str, item: bool = False) -> TypeAdapter[Any]:
    """Operand validator: enforces the type, not constraints (`age > -1` is legitimate)."""
    return TypeAdapter(operand_type(model, name, item))


def owner_of(ref: FieldRef[Any, Any]) -> tuple[type[Embedded], str]:
    """Model that declares the leaf of the path, and the field name."""
    model: type[Embedded] = ref.model
    for name in ref.path[:-1]:
        model = typing.cast("Any", metadata(model)[name].embedded)
    return model, ref.path[-1]
