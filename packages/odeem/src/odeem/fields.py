"""Declaración de campos (`Attr`), marcadores y expresiones tipadas (`FieldRef`).

`Attr[T]` es un descriptor de acceso dual: `Note.title` es una referencia de campo
ligada a `Note`, y `note.title` es el valor normal de tipo `T`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, NoReturn, cast, get_args, overload

from bson import ObjectId
from pydantic import Field, GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema

# --------------------------------------------------------------------------- marcadores


@dataclass(frozen=True, slots=True)
class Marker:
    """Base de los metadatos propios de Odeem dentro de `Annotated`."""


@dataclass(frozen=True, slots=True)
class Generated(Marker):
    """Odeem genera el valor en el cliente al materializar una creación."""


@dataclass(frozen=True, slots=True)
class CreatedAt(Marker):
    """Fecha UTC administrada: se fija al insertar."""


@dataclass(frozen=True, slots=True)
class UpdatedAt(Marker):
    """Fecha UTC administrada: se fija al insertar y en cada actualización."""


@dataclass(frozen=True, slots=True)
class Internal(Marker):
    """El campo no puede aparecer en contratos externos."""


@dataclass(frozen=True, slots=True)
class BsonName(Marker):
    """Nombre del campo en MongoDB."""

    name: str


@dataclass(frozen=True, slots=True)
class UniqueIndex(Marker):
    """Índice único declarado. Declararlo no lo crea."""


@dataclass(frozen=True, slots=True)
class NotPersisted(Marker):
    """Campo de un contrato que no existe en el modelo de origen."""


class _ObjectIdSchema:
    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        def parse(value: str) -> ObjectId:
            if not ObjectId.is_valid(value):
                raise ValueError("ObjectId inválido")
            return ObjectId(value)

        text = core_schema.no_info_plain_validator_function(parse)
        from_text = core_schema.chain_schema([core_schema.str_schema(), text])
        return core_schema.json_or_python_schema(
            json_schema=from_text,
            python_schema=core_schema.lax_or_strict_schema(
                lax_schema=core_schema.union_schema(
                    [core_schema.is_instance_schema(ObjectId), from_text]
                ),
                strict_schema=core_schema.is_instance_schema(ObjectId),
            ),
            serialization=core_schema.to_string_ser_schema(when_used="json"),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return {"type": "string", "pattern": "^[0-9a-fA-F]{24}$"}


Id = Annotated[ObjectId, _ObjectIdSchema]
"""ObjectId que valida desde texto en modo laxo y se serializa como texto en JSON."""


# --------------------------------------------------------------------------- expresiones


@dataclass(frozen=True, slots=True)
class Expr[M]:
    """Nodo inmutable de predicado sobre el modelo `M`."""

    model: type[M]

    def __and__(self, other: Expr[M]) -> Expr[M]:
        return Logical(self.model, "$and", (self, other))

    def __or__(self, other: Expr[M]) -> Expr[M]:
        return Logical(self.model, "$or", (self, other))

    def __invert__(self) -> Expr[M]:
        return Logical(self.model, "$nor", (self,))

    def __bool__(self) -> NoReturn:
        raise TypeError("Una expresión no tiene valor booleano; combina con &, | y ~")


@dataclass(frozen=True, slots=True)
class Compare[M](Expr[M]):
    op: str
    field: FieldRef[M, Any]
    value: Any


@dataclass(frozen=True, slots=True)
class Logical[M](Expr[M]):
    op: str
    items: tuple[Expr[M], ...]


@dataclass(frozen=True, slots=True)
class Order[M]:
    model: type[M]
    field: FieldRef[M, Any]
    direction: int


@dataclass(frozen=True, slots=True)
class FieldRef[M, T]:
    """Referencia a una ruta de `M` cuyo valor es `T`.

    Sólo ofrece métodos explícitos: `==` devolvería `bool` para los analizadores y
    aceptaría cualquier operando.
    """

    model: type[M]
    path: tuple[str, ...]

    def _compare(self, op: str, value: object) -> Expr[M]:
        return Compare(self.model, op, self, value)

    def eq(self, value: T) -> Expr[M]:
        return self._compare("$eq", value)

    def ne(self, value: T) -> Expr[M]:
        return self._compare("$ne", value)

    def gt(self, value: T) -> Expr[M]:
        return self._compare("$gt", value)

    def gte(self, value: T) -> Expr[M]:
        return self._compare("$gte", value)

    def lt(self, value: T) -> Expr[M]:
        return self._compare("$lt", value)

    def lte(self, value: T) -> Expr[M]:
        return self._compare("$lte", value)

    def in_(self, values: Iterable[T]) -> Expr[M]:
        return self._compare("$in", tuple(values))

    def contains[E](self: FieldRef[M, list[E]], value: E) -> Expr[M]:
        """La lista contiene `value`."""
        return Compare(self.model, "contains", self, value)

    def asc(self) -> Order[M]:
        return Order(self.model, self, 1)

    def desc(self) -> Order[M]:
        return Order(self.model, self, -1)

    @overload
    def at[E, U](self: FieldRef[M, list[E]], field: FieldRef[E, U]) -> FieldRef[M, U]: ...
    @overload
    def at[E, U](self: FieldRef[M, E | None], field: FieldRef[E, U]) -> FieldRef[M, U]: ...
    def at(self, field: FieldRef[Any, Any]) -> FieldRef[M, Any]:
        """Desciende a un subdocumento: `Note.author.at(Author.name)`."""
        from .meta import check_nested

        check_nested(self, field)
        return FieldRef(self.model, (*self.path, *field.path))

    def __bool__(self) -> NoReturn:
        raise TypeError("Una referencia de campo no tiene valor booleano")

    def __str__(self) -> str:
        return f"{self.model.__name__}.{'.'.join(self.path)}"


class Attr[T]:
    """Campo persistido de tipo `T`."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    @overload
    def __get__[M](self, instance: None, owner: type[M]) -> FieldRef[M, T]: ...
    @overload
    def __get__(self, instance: object, owner: type[Any] | None = None) -> T: ...
    def __get__(self, instance: object | None, owner: type[Any] | None = None) -> Any:
        # Sin `__set__` en ejecución es un descriptor "non-data": en una instancia gana
        # el valor de `__dict__`, así que aquí sólo llegan los accesos desde la clase.
        if instance is not None or owner is None:
            raise AttributeError(self.name)
        if "__odeem_fields_ready__" not in owner.__dict__:
            # Pydantic consulta `getattr(cls, campo)` para buscar defaults mientras
            # construye una subclase; no debe confundir la referencia con un default.
            raise AttributeError(self.name)
        return FieldRef(owner, (self.name,))

    if TYPE_CHECKING:
        # Sólo para analizadores: da el tipo de `__init__` y de la asignación.
        def __set__(self, instance: object, value: T) -> None: ...

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        args = get_args(source)
        if not args:
            raise TypeError("Attr necesita un tipo: Attr[str]")
        return handler.generate_schema(args[0])


def default[T](value: T) -> Attr[T]:
    """Valor por defecto de un `Attr`, con comprobación estática del tipo."""
    return cast("Attr[T]", Field(default=value))


def default_factory[T](factory: type[T]) -> Attr[T]:
    return cast("Attr[T]", Field(default_factory=factory))
