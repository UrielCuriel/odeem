"""Contracts: explicit field selection, checked against the source model."""

from __future__ import annotations

import annotationlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from types import MappingProxyType
from typing import Any, ClassVar, cast, get_args, get_origin

from bson import ObjectId
from pydantic import BaseModel, ConfigDict, Field, create_model
from pydantic.fields import FieldInfo

from .errors import InvalidContractError
from .fields import Marker, NotPersisted
from .meta import (
    DESCRIPTION_FORMAT,
    FieldMeta,
    annotate,
    discriminators,
    embedded_models,
    is_nullable,
    is_union,
    metadata,
    options,
    require_kind,
    unwrap,
)
from .model import Embedded, Model


class _Omitted:
    def __repr__(self) -> str:
        return "<omitido>"


OMITTED = _Omitted()


def _omit() -> Any:
    return OMITTED


def omitted() -> Any:
    """Mark a field as omittable without making it nullable.

    Reading an omitted field raises `AttributeError`; `provided()` lists the present ones.
    """
    return Field(default_factory=_omit)


class Contract[M: Embedded](BaseModel):
    """Read or write boundary of `M`.

    Subclasses repeat names and types, which is what type checkers read, and inherit the
    constraints and validators the model declares in `Annotated`.
    """

    model_config = ConfigDict(
        extra="forbid", from_attributes=True, validate_by_name=True, validate_by_alias=True
    )

    __odeem_source__: ClassVar[type[Embedded] | None] = None
    __odeem_internal__: ClassVar[bool] = False
    __odeem_omittable__: ClassVar[tuple[str, ...]] = ()

    def __init_subclass__(cls, *, internal: bool = False, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for base in cls.__bases__:
            args = getattr(base, "__pydantic_generic_metadata__", {}).get("args", ())
            if args and isinstance(args[0], type) and issubclass(args[0], Embedded):
                cls.__odeem_source__ = args[0]
        cls.__odeem_internal__ = internal or cls.__odeem_internal__
        if cls.__odeem_source__ is not None:
            _bind(cls, cls.__odeem_source__)

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        if cls.model_config.get("extra") != "forbid":
            raise InvalidContractError(f"{cls.__name__}: a contract always forbids extra fields")
        cls.__odeem_omittable__ = tuple(
            name for name, info in cls.model_fields.items() if info.default_factory is _omit
        )

    def model_post_init(self, context: Any, /) -> None:
        for name in self.__odeem_omittable__:
            if self.__dict__.get(name) is OMITTED:
                object.__delattr__(self, name)

    def provided(self) -> dict[str, Any]:
        """Values present in the input, without omitted or non-persisted fields."""
        values = self.__dict__
        return {name: values[name] for name in _persisted(type(self)) if name in values}


@cache
def _persisted(contract: type[Contract[Any]]) -> tuple[str, ...]:
    return tuple(
        name
        for name, info in contract.model_fields.items()
        if not any(isinstance(m, NotPersisted) for m in info.metadata)
    )


def _bind(cls: type[Contract[Any]], source: type[Embedded]) -> None:
    try:
        declared = annotationlib.get_annotations(cls, eval_str=True)
    except NameError as error:
        raise InvalidContractError(f"{cls.__name__}: unresolved type ({error})") from error
    if not declared:
        return
    bound: dict[str, Any] = {}
    for name, tp in declared.items():
        if ClassVar in (tp, get_origin(tp)) or name.startswith("_"):
            bound[name] = tp
        elif any(isinstance(m, NotPersisted) for m in unwrap(tp)[1]):
            if name in source.model_fields:
                raise InvalidContractError(f"{cls.__name__}.{name} does exist in {source.__name__}")
            bound[name] = tp
        else:
            bound[name] = _inherit(cls, source, name, tp)
    cls.__annotations__ = bound


def _inherit(cls: type[Contract[Any]], source: type[Embedded], name: str, tp: Any) -> Any:
    where = f"{cls.__name__}.{name}"
    field = metadata(source).fields.get(name)
    if field is None:
        raise InvalidContractError(f"{where}: {source.__name__} has no such field")
    if field.internal and not cls.__odeem_internal__:
        raise InvalidContractError(f"{where} is internal; pass internal=True if this is deliberate")
    if field.method_validators:
        raise InvalidContractError(
            f"{where}: the model validates it with @field_validator {field.method_validators}, "
            "which cannot be inherited; declare the validator in Annotated"
        )
    base, own = unwrap(tp)
    if not _compatible(base, field.annotation):
        raise InvalidContractError(f"{where}: the type does not match the one in {source.__name__}")
    if not cls.__odeem_internal__ and _exposes_internal(base):
        raise InvalidContractError(
            f"{where}: the embedded model has internal fields; use a nested Contract"
        )
    # Constraints declared by the contract are added to the inherited ones.
    extra = tuple(m for m in own if not isinstance(m, Marker) and m not in field.constraints)
    target = base if _contract_in(base) else field.annotation
    result = annotate(target, (*field.constraints, *extra))
    if field.variants and target is base and not _tells_apart(result, field.variants.discriminator):
        raise InvalidContractError(
            f"{where}: a union of contracts needs the discriminator of the model, "
            f"{field.variants.discriminator!r}"
        )
    return result


def _tells_apart(tp: Any, discriminator: str) -> bool:
    """Whether every union of contracts in the type declares the discriminator."""
    base, _ = unwrap(tp)
    if is_union(base):
        members = [unwrap(o)[0] for o in options(base)]
        if sum(isinstance(m, type) and issubclass(m, Contract) for m in members) > 1:
            return discriminators(tp) == {discriminator}
    return all(_tells_apart(a, discriminator) for a in get_args(base))


def _compatible(declared: Any, source: Any) -> bool:
    declared, _ = unwrap(declared)
    source, _ = unwrap(source)
    if isinstance(declared, type) and issubclass(declared, Contract):
        return declared.__odeem_source__ is source
    if is_union(declared) or is_union(source):
        if not (is_union(declared) and is_union(source)):
            return False
        left, right = options(declared), options(source)
        return (
            len(left) == len(right)
            and is_nullable(declared) == is_nullable(source)
            and all(any(_compatible(a, b) for b in right) for a in left)
        )
    if get_origin(declared) is None and get_origin(source) is None:
        return bool(declared == source)
    left_args, right_args = get_args(declared), get_args(source)
    return (
        get_origin(declared) == get_origin(source)
        and len(left_args) == len(right_args)
        and all(_compatible(a, b) for a, b in zip(left_args, right_args, strict=True))
    )


def _contract_in(tp: Any) -> bool:
    base, _ = unwrap(tp)
    if isinstance(base, type) and issubclass(base, Contract):
        return True
    return any(_contract_in(a) for a in get_args(base))


def _exposes_internal(tp: Any) -> bool:
    if _contract_in(tp):
        return False
    pending = list(embedded_models(tp))
    seen = set(pending)  # A model may contain itself.
    while pending:
        for f in metadata(pending.pop()).fields.values():
            if f.internal:
                return True
            inner = [m for m in embedded_models(f.annotation) if m not in seen]
            seen.update(inner)
            pending += inner
    return False


# --------------------------------------------------------------------------- metadata


@dataclass(frozen=True, slots=True)
class ContractFieldMeta:
    """Descriptor of a contract field. See `contract_metadata()`."""

    name: str
    alias: str | None
    """Name at the boundary (e.g. HTTP), independent from the BSON name."""
    required: bool
    omittable: bool
    source: FieldMeta | None
    """Model field; `None` when the contract declares it with `NotPersisted`."""


@dataclass(frozen=True, slots=True)
class ContractMeta:
    """Descriptor of a contract. See `contract_metadata()`."""

    contract: type[Contract[Any]]
    source: type[Embedded]
    internal: bool
    fields: Mapping[str, ContractFieldMeta]
    unchecked_validators: tuple[str, ...]
    """The model's `@model_validator`s: run on the full entity, not on the contract."""

    def describe(self) -> dict[str, Any]:
        """JSON-serializable view, without default values or code."""
        return {
            "format": DESCRIPTION_FORMAT,
            "contract": self.contract.__name__,
            "source": self.source.__name__,
            "internal": self.internal,
            "unchecked_validators": list(self.unchecked_validators),
            "fields": [
                {
                    "name": f.name,
                    "alias": f.alias,
                    "required": f.required,
                    "omittable": f.omittable,
                    "persisted": f.source is not None,
                }
                for f in self.fields.values()
            ],
        }


@cache
def contract_metadata(contract: type[Contract[Any]]) -> ContractMeta:
    """Immutable descriptor of a contract. Performs no IO."""
    source = contract.__odeem_source__
    if source is None:
        raise InvalidContractError(
            f"{contract.__name__} does not name its model: use Contract[Model]"
        )
    meta = metadata(source)
    return ContractMeta(
        contract=contract,
        source=source,
        internal=contract.__odeem_internal__,
        fields=MappingProxyType(
            {
                name: ContractFieldMeta(
                    name=name,
                    alias=info.alias,
                    required=info.is_required(),
                    omittable=info.default_factory is _omit,
                    source=meta.fields.get(name),
                )
                for name, info in contract.model_fields.items()
            }
        ),
        unchecked_validators=meta.model_validators,
    )


# --------------------------------------------------------------------------- derivation

type _Shape = tuple[frozenset[str], bool, bool]
_derived: dict[tuple[type[Embedded], str], tuple[_Shape, type[Contract[Any]]]] = {}


def derive(
    source: type[Embedded], name: str, include: tuple[str, ...], partial: bool, internal: bool
) -> type[Contract[Any]]:
    """Dynamic contract. The same request returns the same class."""
    shape: _Shape = (frozenset(include), partial, internal)
    if known := _derived.get((source, name)):
        if known[0] != shape:
            raise InvalidContractError(
                f"{name}: {source.__name__} already has a different contract with that name"
            )
        return known[1]
    contract = _derive(source, name, include, partial, internal)
    _derived[source, name] = (shape, contract)
    return contract


def _derive(
    source: type[Embedded], name: str, include: tuple[str, ...], partial: bool, internal: bool
) -> type[Contract[Any]]:
    meta = metadata(source)
    fields: dict[str, Any] = {}
    for key in include:
        if key not in meta.fields:
            raise InvalidContractError(f"{name}.{key}: {source.__name__} has no such field")
        info: FieldInfo = source.model_fields[key]
        value: Any = ...
        if partial:
            value = omitted()
        elif not info.is_required():
            value = (
                Field(default_factory=info.default_factory)
                if info.default_factory
                else Field(default=info.default)
            )
        fields[key] = (meta.fields[key].annotation, value)
    base = cast("Any", Contract)[source]
    return cast(
        "type[Contract[Any]]",
        create_model(name, __base__=base, __cls_kwargs__={"internal": internal}, **fields),
    )


# ------------------------------------------------------------------- entity creation


_PLAIN = frozenset({type(None), bool, int, float, str, datetime, ObjectId})


def plain(value: Any) -> Any:
    """Turn nested contracts into data the model can validate."""
    if type(value) in _PLAIN:
        return value
    if isinstance(value, Contract):
        return {k: plain(v) for k, v in value.provided().items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    return value


def materialize[E: Model](
    model: type[E], data: Contract[E], *, now: datetime, internal: Mapping[str, Any] | None = None
) -> E:
    """Build the full entity from a contract without touching MongoDB."""
    require_kind(model)
    meta = metadata(model)
    source = type(data).__odeem_source__
    if source is None or not issubclass(model, source):
        raise InvalidContractError(f"{type(data).__name__} is not a contract of {model.__name__}")
    values = plain(data)
    internal = internal or {}
    for name in (*values, *internal):
        field = meta.fields.get(name)
        if field is None:
            raise InvalidContractError(f"{model.__name__} has no field {name!r}")
        if field.managed == "kind" and values.get(name) == model.__odeem_kind__:
            continue  # A client may send it to say which contract it is using.
        if field.managed:
            raise InvalidContractError(f"{model.__name__}.{name} is managed by Odeem")
    if both := values.keys() & internal.keys():
        raise InvalidContractError(f"Duplicate values: {sorted(both)}")
    values |= internal
    for field in _managed(model):
        values[field.name] = _managed_value(model, field, now)
    # Contracts give field names. A dict in `internal` was written by hand, maybe with aliases.
    by_hand = bool(internal) and any(
        isinstance(value, (dict, list, tuple)) for value in internal.values()
    )
    return model.model_validate(values, by_alias=None if by_hand else False, by_name=True)


@cache
def _managed(model: type[Model]) -> tuple[FieldMeta, ...]:
    return tuple(f for f in metadata(model).fields.values() if f.managed)


def _managed_value(model: type[Model], field: FieldMeta, now: datetime) -> Any:
    if field.managed == "revision":
        return 1
    if field.managed == "kind":
        return model.__odeem_kind__
    if field.managed != "generated":
        return now
    if field.annotation is not ObjectId:
        raise InvalidContractError(
            f"{model.__name__}.{field.name}: Generated only supports ObjectId"
        )
    return ObjectId()
