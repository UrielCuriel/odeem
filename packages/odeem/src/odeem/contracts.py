"""Contratos: selección positiva de campos, verificada contra el modelo de origen."""

from __future__ import annotations

import annotationlib
from collections.abc import Mapping
from datetime import datetime
from typing import Any, ClassVar, cast, get_args, get_origin

from bson import ObjectId
from pydantic import BaseModel, ConfigDict, Field, create_model
from pydantic.fields import FieldInfo

from .errors import InvalidContractError
from .fields import Marker, NotPersisted
from .meta import FieldMeta, annotate, embedded_in, is_union, metadata, unwrap
from .model import Embedded, Model


class _Omitted:
    def __repr__(self) -> str:
        return "<omitido>"


OMITTED = _Omitted()


def omitted() -> Any:
    """Marca un campo como opcional por omisión, sin volverlo nullable.

    Leer un campo omitido lanza `AttributeError`; `provided()` sólo da los presentes.
    """
    return Field(default_factory=lambda: OMITTED)


class Contract[M: Embedded](BaseModel):
    """Frontera de lectura o escritura de `M`.

    La subclase repite nombre y tipo, que es lo que leen los analizadores, y hereda del
    modelo las restricciones y validadores declarados en `Annotated`.
    """

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    __odeem_source__: ClassVar[type[Embedded] | None] = None
    __odeem_internal__: ClassVar[bool] = False

    def __init_subclass__(cls, *, internal: bool = False, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for base in cls.__bases__:
            args = getattr(base, "__pydantic_generic_metadata__", {}).get("args", ())
            if args and isinstance(args[0], type) and issubclass(args[0], Embedded):
                cls.__odeem_source__ = args[0]
        cls.__odeem_internal__ = internal or cls.__odeem_internal__
        if cls.__odeem_source__ is not None:
            _bind(cls, cls.__odeem_source__)

    def model_post_init(self, context: Any, /) -> None:
        for name, value in list(self.__dict__.items()):
            if value is OMITTED:
                object.__delattr__(self, name)

    def provided(self) -> dict[str, Any]:
        """Valores presentes en la entrada, sin los omitidos ni los no persistentes."""
        return {
            name: getattr(self, name)
            for name, info in type(self).model_fields.items()
            if name in self.__dict__ and not any(isinstance(m, NotPersisted) for m in info.metadata)
        }


def _bind(cls: type[Contract[Any]], source: type[Embedded]) -> None:
    try:
        declared = annotationlib.get_annotations(cls, eval_str=True)
    except NameError as error:
        raise InvalidContractError(f"{cls.__name__}: tipo sin resolver ({error})") from error
    if not declared:
        return
    bound: dict[str, Any] = {}
    for name, tp in declared.items():
        if ClassVar in (tp, get_origin(tp)) or name.startswith("_"):
            bound[name] = tp
        elif any(isinstance(m, NotPersisted) for m in unwrap(tp)[1]):
            if name in source.model_fields:
                raise InvalidContractError(f"{cls.__name__}.{name} sí existe en {source.__name__}")
            bound[name] = tp
        else:
            bound[name] = _inherit(cls, source, name, tp)
    cls.__annotations__ = bound


def _inherit(cls: type[Contract[Any]], source: type[Embedded], name: str, tp: Any) -> Any:
    where = f"{cls.__name__}.{name}"
    field = metadata(source).fields.get(name)
    if field is None:
        raise InvalidContractError(f"{where}: {source.__name__} no tiene ese campo")
    if field.internal and not cls.__odeem_internal__:
        raise InvalidContractError(f"{where} es interno; usa internal=True si es deliberado")
    if field.method_validators:
        raise InvalidContractError(
            f"{where}: el modelo lo valida con @field_validator {field.method_validators}, que no "
            "se puede heredar; declara el validador en Annotated"
        )
    base, own = unwrap(tp)
    if not _compatible(base, field.annotation):
        raise InvalidContractError(f"{where}: el tipo no coincide con el de {source.__name__}")
    if not cls.__odeem_internal__ and _exposes_internal(base):
        raise InvalidContractError(
            f"{where}: el subdocumento tiene campos internos; usa un Contract anidado"
        )
    # Las restricciones propias del contrato se suman a las heredadas.
    extra = tuple(m for m in own if not isinstance(m, Marker) and m not in field.constraints)
    target = base if _contract_in(base) else field.annotation
    return annotate(target, (*field.constraints, *extra))


def _compatible(declared: Any, source: Any) -> bool:
    declared, _ = unwrap(declared)
    source, _ = unwrap(source)
    if isinstance(declared, type) and issubclass(declared, Contract):
        return declared.__odeem_source__ is source
    if is_union(declared) or is_union(source):
        if not (is_union(declared) and is_union(source)):
            return False
        left, right = list(get_args(declared)), list(get_args(source))
        return len(left) == len(right) and all(any(_compatible(a, b) for b in right) for a in left)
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
    if _contract_in(tp) or (model := embedded_in(tp)) is None:
        return False
    return any(
        f.internal or _exposes_internal(f.annotation) for f in metadata(model).fields.values()
    )


def derive(
    source: type[Embedded], name: str, include: tuple[str, ...], partial: bool, internal: bool
) -> type[Contract[Any]]:
    meta = metadata(source)
    fields: dict[str, Any] = {}
    for key in include:
        if key not in meta.fields:
            raise InvalidContractError(f"{name}.{key}: {source.__name__} no tiene ese campo")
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


# ------------------------------------------------------------------- creación de entidades


def plain(value: Any) -> Any:
    """Convierte contratos anidados en datos que el modelo pueda validar."""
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
    """Construye la entidad completa a partir de un contrato, sin acceder a MongoDB."""
    meta = metadata(model)
    source = type(data).__odeem_source__
    if source is None or not issubclass(model, source):
        raise InvalidContractError(f"{type(data).__name__} no es un contrato de {model.__name__}")
    values = plain(data)
    internal = internal or {}
    for name in (*values, *internal):
        field = meta.fields.get(name)
        if field is None:
            raise InvalidContractError(f"{model.__name__} no tiene el campo {name!r}")
        if field.managed:
            raise InvalidContractError(f"{model.__name__}.{name} lo administra Odeem")
    if both := values.keys() & internal.keys():
        raise InvalidContractError(f"Valores duplicados: {sorted(both)}")
    values |= internal
    for field in meta.fields.values():
        if field.managed:
            values[field.name] = _managed_value(model, field, now)
    return model.model_validate(values)


def _managed_value(model: type[Model], field: FieldMeta, now: datetime) -> Any:
    if field.managed != "generated":
        return now
    if field.annotation is not ObjectId:
        raise InvalidContractError(f"{model.__name__}.{field.name}: Generated sólo admite ObjectId")
    return ObjectId()
