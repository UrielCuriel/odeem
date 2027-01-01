"""Public metadata, resolved from the class with no connection or registry."""

from __future__ import annotations

import types
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, is_dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import cache
from pathlib import PurePath
from re import Pattern
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    NewType,
    TypeAliasType,
    Union,
    cast,
    get_args,
    get_origin,
)
from uuid import UUID

from annotated_types import BaseMetadata, GroupedMetadata, Predicate
from bson import Decimal128, Int64, ObjectId
from pydantic import (
    AnyUrl,
    BaseModel,
    Discriminator,
    FutureDate,
    PastDate,
    SecretBytes,
    SecretStr,
    TypeAdapter,
    ValidationError,
)
from pydantic.fields import FieldInfo

from .errors import InvalidModelError, InvalidQueryError, UnknownKindError
from .fields import (
    Attr,
    BsonName,
    CreatedAt,
    Expr,
    FieldRef,
    Generated,
    Internal,
    Kind,
    Logical,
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

type Managed = Literal["generated", "created_at", "updated_at", "revision", "kind"]
_MANAGED: dict[type[Marker], Managed] = {
    Generated: "generated",
    CreatedAt: "created_at",
    UpdatedAt: "updated_at",
    Revision: "revision",
    Kind: "kind",
}


RESERVED_NAME = "__odeem_new"
"""BSON name that no model can declare: an upsert recognises with it the document it inserts."""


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


def same_declaration(one: Any, other: Any) -> bool:
    """Whether two types, or their metadata, accept and store the same.

    Pydantic compares each `Field()` by identity, so two equal ones are different with `==`. What
    only documents the field, such as its description, does not count, nor what does nothing here.
    """
    if one == other:
        return True
    if isinstance(one, tuple):
        return (
            isinstance(other, tuple)
            and len(one) == len(other)
            and all(same_declaration(a, b) for a, b in zip(one, other, strict=True))
        )
    if isinstance(one, FieldInfo):
        return isinstance(other, FieldInfo) and same_declaration(
            (one.discriminator, *one.metadata),
            (other.discriminator, *other.metadata),
        )
    if isinstance(one, BaseMetadata):
        # What `Field(pattern=...)` stores has no `==` either.
        state = getattr(one, "__dict__", None)
        return type(one) is type(other) and bool(state) and state == vars(other)
    origin = get_origin(one)
    return (
        origin is not None
        and origin is get_origin(other)
        and same_declaration(get_args(one), get_args(other))
    )


def has_validators(tp: Any) -> bool:
    """Whether `Annotated` declares functions that see the whole value, also in a union."""
    base, marks = unwrap(tp)
    for mark in marks:
        for item in (mark, *mark.metadata) if isinstance(mark, FieldInfo) else (mark,):
            if isinstance(item, Predicate) or (
                hasattr(item, "__get_pydantic_core_schema__")
                and not isinstance(item, Discriminator)
            ):
                return True
    return is_union(base) and any(has_validators(a) for a in get_args(base))


def is_nullable(tp: Any) -> bool:
    """Whether a union accepts `None`, itself or through a union inside it."""
    return is_union(tp) and any(
        arg is type(None) or is_nullable(unwrap(arg)[0]) for arg in get_args(tp)
    )


KINDS = frozenset({str, int, Int64})
"""Stored types of a discriminator. Others may be unhashable, or equal to one of these."""


@dataclass(frozen=True, slots=True)
class Variants:
    """Embedded models of a discriminated union. See `FieldMeta.variants`."""

    discriminator: str
    """Field that every variant declares, with a `Literal` of its own."""
    bson_name: str
    models: Mapping[Any, type[Embedded]]
    """Model of each stored value of the discriminator."""

    def of(self, document: Mapping[str, Any]) -> type[Embedded] | None:
        """Model that describes a stored document, or `None` if it is none of them."""
        return self.model_for(document.get(self.bson_name))

    def model_for(self, value: Any) -> type[Embedded] | None:
        """Model of a stored value of the discriminator."""
        kind = value if type(value) in KINDS else stored_kind(value)
        return None if kind is None else self.models.get(kind)

    def condition(self, models: tuple[type[Embedded], ...]) -> dict[str, Any]:
        """Filter for the discriminator that only these variants meet."""
        values = [value for value, model in self.models.items() if model in models]
        return exactly({"$eq": values[0]} if len(values) == 1 else {"$in": values})


def stored_kind(value: Any) -> str | int | None:
    """Value of a discriminator, from the type it was stored with, or `None` if it cannot be one.

    As in the filters of MongoDB, `1.0` is `1` and `true` is not. In Python, `1 == True`.
    """
    if type(value) in KINDS:
        return cast("str | int", value)
    number = value.to_decimal() if isinstance(value, Decimal128) else value
    if isinstance(number, float):
        return int(number) if number.is_integer() else None
    if isinstance(number, Decimal) and number.is_finite() and number == number.to_integral_value():
        return int(number)
    return None


def options(base: Any) -> list[Any]:
    """Members of a union, `None` aside, including those of the unions inside it."""
    found: list[Any] = []
    for arg in get_args(base):
        inner, _ = unwrap(arg)
        found += options(inner) if is_union(inner) else [arg] if inner is not type(None) else []
    return found


def discriminators(tp: Any) -> set[Any]:
    """What tells apart the members of a union, as declared in it or in a union inside it."""
    base, meta = unwrap(tp)
    if not is_union(base):
        return set()
    found = {m.discriminator for m in meta if isinstance(m, (FieldInfo, Discriminator))}
    return (found - {None}).union(*(discriminators(arg) for arg in get_args(base)))


def variants_of(tp: Any) -> Variants | None:
    """Variants of `X | Y` or `X | Y | None`, but not of a list or a dict of them."""
    from .model import Embedded

    base, _ = unwrap(tp)
    if not is_union(base):
        return None
    models = [unwrap(option)[0] for option in options(base)]
    if len(set(models)) < 2 or not all(
        isinstance(m, type) and issubclass(m, Embedded) for m in models
    ):
        return None
    names = " | ".join(m.__name__ for m in models)
    declared = discriminators(tp)
    if len(declared) != 1 or not isinstance(name := declared.pop(), str):
        raise InvalidModelError(
            f"{names}: a union of embedded models needs the name of one field that tells them "
            'apart: Annotated[X | Y, Field(discriminator="kind")]'
        )
    by_value: dict[Any, type[Embedded]] = {}
    bson_names: set[str] = set()
    for model in models:
        info = model.model_fields.get(name)
        literal, inner = unwrap(info.annotation) if info else (None, ())
        if info is None or get_origin(literal) is not Literal:
            raise InvalidModelError(f"{names}: {model.__name__}.{name} must be a Literal")
        markers = (m for m in (*inner, *info.metadata) if isinstance(m, BsonName))
        bson_names.add(next((m.name for m in markers), name))
        for value in get_args(literal):
            # Pydantic does not turn a stored value into the enum member of a `Literal`.
            if type(value) not in (str, int):
                raise InvalidModelError(
                    f"{model.__name__}.{name}: a discriminator is a Literal of str or int"
                )
            if by_value.setdefault(value, model) is not model:
                raise InvalidModelError(f"{names}: two models have the same {name!r}")
    if len(bson_names) > 1:
        raise InvalidModelError(f"{names}: {name!r} must have the same BSON name in all of them")
    return Variants(name, bson_names.pop(), types.MappingProxyType(by_value))


def variants_in(tp: Any) -> Variants | None:
    """Like `variants_of()`, but also inside a list, a dict, etc."""
    if (own := variants_of(tp)) is not None:
        return own
    base, _ = unwrap(tp)
    if get_origin(base) is Ref:
        return None
    return next((v for arg in get_args(base) if (v := variants_in(arg)) is not None), None)


def embedded_models(tp: Any) -> tuple[type[Embedded], ...]:
    """Embedded models inside `X`, `X | None`, `list[X]`, `X | Y`, etc."""
    from .model import Embedded

    base, _ = unwrap(tp)
    if isinstance(base, type) and issubclass(base, Embedded):
        return (base,)
    if get_origin(base) is Ref:
        return ()  # Only the identity is stored, not the model.
    args = options(base) if is_union(base) else get_args(base)
    return tuple(dict.fromkeys(m for arg in args for m in embedded_models(arg)))


def embedded_in(tp: Any) -> type[Embedded] | None:
    """Embedded model inside the type. In a union of several, the first one."""
    return next(iter(embedded_models(tp)), None)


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


_STORED = (
    *(bool, int, float, str, bytes, datetime, Decimal, UUID, Enum),
    *(ObjectId, Decimal128, Int64),
    *(Mapping, list, tuple, set, frozenset),
)
"""What the codec can store, embedded models and references aside."""
_NOT_STORED: tuple[tuple[tuple[Any, ...], str], ...] = (
    ((date, PastDate, FutureDate), "use datetime"),
    ((timedelta,), "use a number, such as the seconds"),
    ((time, complex, Pattern, PurePath, AnyUrl), "use str"),
    ((SecretStr, SecretBytes), "use str or bytes, with Internal()"),
    ((deque,), "use list"),
)
"""Types that never have an encoding, and what to use. Others may: those fail when stored."""
_NOT_KEYS: tuple[Any, ...] = (
    *_STORED,
    *(tp for types_, _ in _NOT_STORED for tp in types_),
    type(None),
)


def _without_encoding(tp: Any) -> str | None:
    """Why some value of the type could never be stored, or `None` if that cannot be known."""
    from .model import Embedded

    base, _ = unwrap(tp)
    if isinstance(base, NewType):
        return _without_encoding(base.__supertype__)
    if get_origin(base) is Ref:
        return None  # Only the identity is stored, and its own model checks it.
    if is_union(base):
        return next((why for a in get_args(base) if (why := _without_encoding(a))), None)
    kind = get_origin(base) or base
    if not isinstance(kind, type):
        return None
    name = kind.__name__
    if issubclass(kind, BaseModel):
        if issubclass(kind, Embedded):
            return None
        return f"{name} is not an embedded model; declare it as class {name}(Embedded)"
    if not issubclass(kind, _STORED):
        for kinds, instead in _NOT_STORED:
            if issubclass(kind, kinds):
                return f"BSON has no type for {name}; {instead}"
        if is_dataclass(kind):
            return f"{name} is a dataclass; declare it as class {name}(Embedded)"
    args = get_args(base)
    if not issubclass(kind, Iterable):
        return None
    if issubclass(kind, Mapping) and args and _never_a_key(args[0]):
        return "the keys of a stored document are str"
    return next((why for a in args if (why := _without_encoding(a))), None)


def _never_a_key(tp: Any) -> bool:
    """Whether some value of the type could never be the key of a stored document."""
    base, _ = unwrap(tp)
    if isinstance(base, NewType):
        return _never_a_key(base.__supertype__)
    if is_union(base):
        return any(_never_a_key(a) for a in get_args(base))
    if get_origin(base) is Literal:
        return not all(isinstance(value, str) for value in get_args(base))
    kind = get_origin(base) or base
    return isinstance(kind, type) and issubclass(kind, _NOT_KEYS) and not issubclass(kind, str)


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
    """The embedded model, also inside a list or a dict. `None` for a union of several."""
    variants: Variants | None
    """The embedded models of a discriminated union, also inside a list or a dict."""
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
    def embedded_models(self) -> tuple[type[Embedded], ...]:
        """Every embedded model the field may hold."""
        if self.variants is not None:
            return tuple(dict.fromkeys(self.variants.models.values()))
        return (self.embedded,) if self.embedded else ()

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
    kind_field: FieldMeta | None
    """The field with `Kind()`, if the model shares its collection with others."""
    kind: str | int | None
    """Value of that field in every document of the model. `None` for a base model."""

    @property
    def kinds(self) -> Mapping[str | int, type[Model]]:
        """Models that share the collection, by kind. Those defined later appear too."""
        root = getattr(self.model, "__odeem_root__", None)
        return types.MappingProxyType(root.__odeem_kinds__ if root else {})

    def __getitem__(self, name: str) -> FieldMeta:
        try:
            return self.fields[name]
        except KeyError:
            raise InvalidQueryError(f"{self.model.__name__} has no field {name!r}") from None

    def resolve(self, path: str) -> tuple[FieldMeta, str]:
        """Metadata and BSON path of a text path such as `"author.name"`."""
        ref: FieldRef[Any, Any] = FieldRef(self.model, tuple(path.split(".")))
        for step in steps(ref)[:-1]:
            _require_path(ref, step)
        return resolve(ref)

    def describe(self) -> dict[str, Any]:
        """JSON-serializable view, without default values or code."""
        return {
            "format": DESCRIPTION_FORMAT,
            "model": self.model.__name__,
            "collection": self.collection,
            "kind": self.kind,
            "kinds": [{"value": k, "model": m.__name__} for k, m in self.kinds.items()],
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
                    "variants": f.variants
                    and {
                        "discriminator": f.variants.discriminator,
                        "models": [
                            {"value": value, "model": model.__name__}
                            for value, model in f.variants.models.items()
                        ],
                    },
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
    kinds = [f for f in fields.values() if f.managed == "kind"]
    if len(kinds) > 1:
        raise InvalidModelError(f"{model.__name__}: only one field can be the kind")
    root = getattr(model, "__odeem_root__", None)
    if root is not None and root is not model:
        _check_family(root, model, fields)
    return ModelMeta(
        model=model,
        collection=getattr(model, "__odeem_collection__", None),
        fields=types.MappingProxyType(fields),
        model_validators=tuple(decorators.model_validators),
        by_bson=types.MappingProxyType(by_bson),
        kind_field=kinds[0] if kinds else None,
        kind=getattr(model, "__odeem_kind__", None),
    )


def _check_family(root: type[Model], model: type[Embedded], fields: dict[str, FieldMeta]) -> None:
    """Operations on the base model must be right for the documents of every kind."""
    where = model.__name__
    for name, base in metadata(root).fields.items():
        own = fields[name]
        if base.managed == "kind":
            kind = getattr(model, "__odeem_kind__", None)
            try:
                if kind is not None:
                    write_adapter(root, name).validate_python(kind, strict=True)
            except ValidationError:
                raise InvalidModelError(
                    f"{where}: its kind is not a valid value of {root.__name__}.{name}"
                ) from None
        elif (
            not same_declaration(own.annotation, base.annotation)
            or not same_declaration(own.metadata, base.metadata)
            or own.method_validators != base.method_validators
            or (own.required and not base.required)
        ):
            raise InvalidModelError(
                f"{where}.{name}: {root.__name__} already declares it, and only its default can "
                "change"
            )
    for name in fields.keys() - metadata(root).fields.keys():
        if (rule := fields[name].managed) in ("updated_at", "revision"):
            raise InvalidModelError(
                f"{where}.{name}: declare it in {root.__name__}, whose updates would otherwise "
                f"leave the {rule} as it was"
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
    if managed == ["kind"]:
        values = get_args(base) if get_origin(base) is Literal else ()
        if base not in (str, int) and not (values and all(type(v) in (str, int) for v in values)):
            raise InvalidModelError(f"{where}: a kind must be a str or an int")
        if not info.is_required() and getattr(model, "__odeem_kind__", None) is None:
            raise InvalidModelError(f"{where}: a kind has no default; pass kind= to each subclass")
    if managed and not issubclass(model, Model):
        raise InvalidModelError(f"{where}: managed values are only supported on a Model")
    names = [m.name for m in markers if isinstance(m, BsonName)]
    if names and (not names[0] or names[0].startswith("$") or "." in names[0]):
        raise InvalidModelError(f"{where}: invalid BSON name")
    if RESERVED_NAME in (name, *names):
        raise InvalidModelError(f"{where}: Odeem reserves the BSON name {RESERVED_NAME!r}")
    identity = issubclass(model, Model) and name == "id"
    if identity and names:
        raise InvalidModelError(f"{where}: the identity is always stored as _id")
    if (why := _without_encoding(base)) is not None:
        raise InvalidModelError(f"{where}: {why}")
    try:
        variants = variants_in(annotate(base, meta))
        models = embedded_models(base)
    except InvalidModelError as error:
        raise InvalidModelError(f"{where}: {error}") from None
    if len(models) > 1 and (variants is None or set(models) != set(variants.models.values())):
        raise InvalidModelError(f"{where}: this combination of embedded models is not supported")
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
        embedded=models[0] if len(models) == 1 else None,
        variants=variants,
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


# --------------------------------------------------------------------------- shared collections


def kind_condition(model: type[Model]) -> dict[str, Any] | None:
    """Filter that leaves out the other models of the collection. `None` if none is needed."""
    root = model.__odeem_root__
    if root is None or root is model:
        return None
    require_kind(model)
    kind = metadata(model).kind_field
    assert kind is not None
    return {kind.bson_name: {"$eq": model.__odeem_kind__}}


def known_kinds(model: type[Model]) -> tuple[str, list[str | int]] | None:
    """BSON name of the kind and the values a base model knows. `None` for any other model."""
    if model.__odeem_root__ is not model:
        return None
    kind = metadata(model).kind_field
    assert kind is not None
    return kind.bson_name, list(model.__odeem_kinds__)


def exactly(condition: Mapping[str, Any]) -> dict[str, Any]:
    """The condition, without the arrays that contain a value that meets it.

    MongoDB looks inside arrays, and a kind stored in one cannot be read.
    """
    return {**condition, "$not": {"$type": "array"}}


def unknown_kind(root: type[Model]) -> UnknownKindError:
    kind = metadata(root).kind_field
    assert kind is not None
    return UnknownKindError(
        f"{root.__name__}: the {kind.name!r} of a stored document is of no known model; is "
        "the module that declares it imported?"
    )


def require_kind(model: type[Model]) -> None:
    """Fail for a base model, of which there are no documents."""
    root = model.__odeem_root__
    if root is not None and model.__odeem_kind__ is None:
        raise InvalidQueryError(
            f"{model.__name__} has no kind of its own: use {root.__name__} for reading all of "
            "them, or a subclass with kind="
        )


def model_of(root: type[Model], document: Mapping[str, Any]) -> type[Model]:
    """Model of a stored document, among those that share the collection."""
    kind = metadata(root).kind_field
    assert kind is not None
    value: Any = document.get(kind.bson_name)
    if type(value) not in KINDS:
        value = stored_kind(value)
    model = root.__odeem_kinds__.get(value)
    if model is None:
        raise unknown_kind(root)
    return model


# --------------------------------------------------------------------------- paths and types


@dataclass(frozen=True, slots=True)
class Step:
    """One name of a path, and the models it can belong to: several only inside a union."""

    owners: tuple[type[Embedded], ...]
    field: FieldMeta


def steps(ref: FieldRef[Any, Any]) -> list[Step]:
    """Metadata of every name in the path."""
    result: list[Step] = []
    owners: tuple[type[Embedded], ...] = (ref.model,)
    for position, name in enumerate(ref.path):
        if len(owners) == 1:
            leaf = metadata(owners[0])[name]
        elif not owners:
            raise InvalidQueryError(f"{ref}: {name!r} is not inside an embedded model")
        else:
            owners, leaf = _in_union(ref, position, owners)
        result.append(Step(owners, leaf))
        owners = (leaf.embedded,) if leaf.embedded is not None else leaf.embedded_models
    return result


def _in_union(
    ref: FieldRef[Any, Any], position: int, owners: tuple[type[Embedded], ...]
) -> tuple[tuple[type[Embedded], ...], FieldMeta]:
    name = ref.path[position]
    chosen = dict(ref.variants).get(position, object)
    found = {
        model: metadata(model).fields[name]
        for model in owners
        if issubclass(model, chosen) and name in metadata(model).fields
    }
    if not found:
        names = " | ".join(m.__name__ for m in owners)
        raise InvalidQueryError(f"{ref}: {names} has no field {name!r}")
    first, *others = found.values()
    if not all(
        same_declaration(
            (f.bson_name, f.annotation, f.metadata),
            (first.bson_name, first.annotation, first.metadata),
        )
        for f in others
    ):
        raise InvalidQueryError(
            f"{ref}: {name!r} is not the same in every variant; use at() with a field of one"
        )
    return tuple(found), first


def resolve(ref: FieldRef[Any, Any]) -> tuple[FieldMeta, str]:
    """Metadata of the leaf and its full BSON path."""
    if len(ref.path) == 1:
        model: type[Embedded] = ref.model
        leaf = metadata(model)[ref.path[0]]
        return leaf, leaf.bson_name
    found = steps(ref)
    return found[-1].field, ".".join(s.field.bson_name for s in found)


def _require_path(ref: FieldRef[Any, Any], step: Step) -> None:
    if not all(reaches_inside(owner, step.field.name) for owner in step.owners):
        raise InvalidQueryError(
            f"{ref}: a path cannot reach the documents inside {step.field.name!r}, which is a dict "
            "or a list of lists"
        )


@cache
def reaches_inside(model: type[Embedded], name: str) -> bool:
    """Whether a path finds every document in the field, whichever of its types is stored.

    MongoDB only looks inside one level of lists. A path that finds some is not enough: a query
    would leave out the others without a word.
    """
    return _all_reachable(metadata(model)[name].validation_type, lists=1)


def _all_reachable(tp: Any, lists: int) -> bool:
    base, _ = unwrap(tp)
    if is_union(base):
        return all(_all_reachable(option, lists) for option in options(base))
    if get_origin(base) in (list, set, frozenset, tuple) and lists:
        return all(_all_reachable(arg, lists - 1) for arg in get_args(base))
    # Text or a number next to the documents hides none of them.
    return isinstance(base, type) or not embedded_models(base)


def nest(outer: FieldRef[Any, Any], inner: FieldRef[Any, Any]) -> FieldRef[Any, Any]:
    """Path of `outer` followed by that of `inner`."""
    last = steps(outer)[-1]
    models = last.field.embedded_models
    if not any(issubclass(m, inner.model) for m in models):
        raise InvalidQueryError(f"{outer} does not contain {inner.model.__name__}")
    _require_path(outer, last)
    size = len(outer.path)
    chosen = ((size, inner.model),) if len(models) > 1 else ()
    later = tuple((size + position, model) for position, model in inner.variants)
    return FieldRef(outer.model, (*outer.path, *inner.path), (*outer.variants, *chosen, *later))


@dataclass(frozen=True, slots=True)
class Place:
    """Where the values that `FieldRef.matches()` looks at are stored."""

    path: tuple[tuple[str, bool], ...]
    """Every name, and whether it holds a list."""
    models: tuple[type[Embedded], ...]
    """The ones that the conditions are about: several only inside a union."""
    kind: Mapping[str, Any] | None
    """In a union, the condition on the discriminator that only those models meet."""


def subjects(exprs: Iterable[Any]) -> frozenset[type[Any]]:
    """Models that the expressions are about."""
    found: set[type[Any]] = set()
    for expr in exprs:
        if not isinstance(expr, Expr):
            raise InvalidQueryError("matches() only accepts Odeem field expressions")
        found |= subjects(expr.items) if isinstance(expr, Logical) else {expr.model}
    return frozenset(found)


@cache
def place(ref: FieldRef[Any, Any], about: frozenset[type[Any]]) -> Place:
    """Where to look for the values of `ref` that conditions on the models `about` can match."""
    found = steps(ref)
    leaf = found[-1].field
    for one in about:
        if not any(issubclass(m, one) for m in leaf.embedded_models):
            raise InvalidQueryError(f"{ref} does not contain {one.__name__}")
    models = tuple(m for m in leaf.embedded_models if all(issubclass(m, one) for one in about))
    if not models:
        names = " and ".join(sorted(one.__name__ for one in about))
        raise InvalidQueryError(f"{ref}: no value is {names} at once; join two matches() with |")
    _require_path(ref, found[-1])
    path: list[tuple[str, bool]] = []
    for step in found:
        in_list = _in_list(step.field.annotation)
        if len(in_list) > 1:
            raise InvalidQueryError(
                f"{ref}: matches() cannot be used with {step.field.name!r}, which holds one "
                "embedded model or a list of them"
            )
        path.append((step.field.bson_name, in_list.pop()))
    kind = None
    if (variants := leaf.variants) is not None:
        kind = {variants.bson_name: variants.condition(models)}
    return Place(tuple(path), models, kind)


def _in_list(tp: Any) -> set[bool]:
    """Whether the embedded models of the type are inside a list. Both, if it accepts either."""
    base, _ = unwrap(tp)
    if is_union(base):
        return {found for option in options(base) for found in _in_list(option)}
    return {not isinstance(base, type)} if embedded_models(base) else set()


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
    # It is part of the type, but `Field()` also holds constraints.
    keep += tuple(
        Discriminator(m.discriminator)
        for m in meta
        if isinstance(m, FieldInfo) and isinstance(m.discriminator, str)
    )
    return annotate(base, keep)


@cache
def write_adapter(model: type[Embedded], name: str) -> TypeAdapter[Any]:
    """Full validator of the field, constraints included."""
    return TypeAdapter(metadata(model)[name].validation_type)


def operand_type(model: type[Embedded], name: str, item: bool = False) -> Any:
    """Type of the values compared with the field, or with its items, unconstrained."""
    tp = metadata(model)[name].validation_type
    if item:
        base, _ = unwrap(tp)
        args = [a for a in get_args(base) if a is not type(None)]
        if is_union(base) and len(args) == 1:
            base, _ = unwrap(args[0])
        kind = get_origin(base)
        same = kind is tuple and get_args(base)[1:] == (Ellipsis,)
        if kind not in (list, set, frozenset) and not same:
            raise InvalidQueryError(
                f"{model.__name__}.{name} is not a list, a set or a tuple of one type"
            )
        tp = get_args(base)[0]
    return _relax(tp)


@cache
def query_adapter(model: type[Embedded], name: str, item: bool = False) -> TypeAdapter[Any]:
    """Operand validator: enforces the type, not constraints (`age > -1` is legitimate)."""
    return TypeAdapter(operand_type(model, name, item))


def owner_of(ref: FieldRef[Any, Any]) -> tuple[type[Embedded], str]:
    """Model that declares the leaf of the path, and the field name."""
    if len(ref.path) == 1:
        return ref.model, ref.path[0]
    return steps(ref)[-1].owners[0], ref.path[-1]
