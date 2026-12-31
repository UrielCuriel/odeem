"""Field declarations (`Attr`), markers and typed expressions (`FieldRef`).

`Attr[T]` is a dual-access descriptor: `Note.title` is a field reference bound to
`Note`, and `note.title` is the plain value of type `T`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, NoReturn, Protocol, cast, get_args, overload

from bson import ObjectId
from pydantic import Field, GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema

# --------------------------------------------------------------------------- markers


@dataclass(frozen=True, slots=True)
class Marker:
    """Base class of Odeem's own metadata inside `Annotated`."""


@dataclass(frozen=True, slots=True)
class Generated(Marker):
    """Odeem generates the value on the client when materializing a creation."""


@dataclass(frozen=True, slots=True)
class CreatedAt(Marker):
    """Managed UTC datetime, set on insert."""


@dataclass(frozen=True, slots=True)
class UpdatedAt(Marker):
    """Managed UTC datetime, set on insert and on every update."""


@dataclass(frozen=True, slots=True)
class Revision(Marker):
    """Managed counter: every write increments it, and `save()` fails if it is outdated."""


@dataclass(frozen=True, slots=True)
class Kind(Marker):
    """The field tells apart the models that share the collection: `class Click(Event, kind=...)`.

    Each of them fixes its value, so it is not assigned by hand.
    """


@dataclass(frozen=True, slots=True)
class Internal(Marker):
    """The field cannot appear in external contracts."""


@dataclass(frozen=True, slots=True)
class BsonName(Marker):
    """Name of the field in MongoDB."""

    name: str


@dataclass(frozen=True, slots=True)
class UniqueIndex(Marker):
    """Declared unique index. Declaring it does not create it."""


@dataclass(frozen=True, slots=True)
class NotPersisted(Marker):
    """Contract field that does not exist in the source model."""


class _ObjectIdSchema:
    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        def parse(value: str) -> ObjectId:
            if not ObjectId.is_valid(value):
                raise ValueError("Invalid ObjectId")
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
"""ObjectId that accepts strings in lax mode and serializes to a string in JSON."""


# --------------------------------------------------------------------------- expressions


@dataclass(frozen=True, slots=True)
class Expr[M]:
    """Immutable predicate node over model `M`."""

    model: type[M]

    def __and__(self, other: Expr[M]) -> Expr[M]:
        return Logical(self.model, "$and", (self, other))

    def __or__(self, other: Expr[M]) -> Expr[M]:
        return Logical(self.model, "$or", (self, other))

    def __invert__(self) -> Expr[M]:
        return Logical(self.model, "$nor", (self,))

    def __bool__(self) -> NoReturn:
        raise TypeError("An expression has no truth value; combine with &, | and ~")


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
    """Sort order by a field, from `FieldRef.asc()` or `FieldRef.desc()`."""

    model: type[M]
    field: FieldRef[M, Any]
    direction: int


class _Inside[E, U](Protocol):
    """A `FieldRef[X, U]` for any `X` that is part of `E`. Only type checkers use it."""

    @property
    def model(self) -> type[E]: ...
    def eq(self, value: U) -> object: ...


@dataclass(frozen=True, slots=True)
class FieldRef[M, T]:
    """Reference to a path of `M` whose value is `T`.

    Only explicit methods are offered: type checkers would see `==` as returning `bool` and
    would accept any operand.
    """

    model: type[M]
    path: tuple[str, ...]
    variants: tuple[tuple[int, type[Any]], ...] = ()
    """Position of each step into a union, and the model `at()` was given there."""

    def _compare(self, op: str, value: object) -> Expr[M]:
        return Compare(self.model, op, self, value)

    def eq(self, value: T) -> Expr[M]:
        """Equal to `value`. With `None`, it also matches documents without the field."""
        return self._compare("$eq", value)

    def ne(self, value: T) -> Expr[M]:
        """Not equal to `value`. Unless it is `None`, documents without the field also match."""
        return self._compare("$ne", value)

    def gt(self, value: T) -> Expr[M]:
        """Greater than `value`."""
        return self._compare("$gt", value)

    def gte(self, value: T) -> Expr[M]:
        """Greater than or equal to `value`."""
        return self._compare("$gte", value)

    def lt(self, value: T) -> Expr[M]:
        """Less than `value`."""
        return self._compare("$lt", value)

    def lte(self, value: T) -> Expr[M]:
        """Less than or equal to `value`."""
        return self._compare("$lte", value)

    def in_(self, values: Iterable[T]) -> Expr[M]:
        """Equal to any of `values`."""
        return self._compare("$in", tuple(values))

    def contains[E](self: FieldRef[M, list[E]], value: E) -> Expr[M]:
        """The list contains `value`."""
        return Compare(self.model, "contains", self, value)

    def asc(self) -> Order[M]:
        """Ascending order by this field."""
        return Order(self.model, self, 1)

    def desc(self) -> Order[M]:
        """Descending order by this field."""
        return Order(self.model, self, -1)

    # `_Inside` and not `FieldRef`, so that a field of one variant fits in a union of them.
    @overload
    def at[E, U](self: FieldRef[M, list[E]], field: _Inside[E, U]) -> FieldRef[M, U]: ...
    @overload
    def at[E, U](self: FieldRef[M, E | None], field: _Inside[E, U]) -> FieldRef[M, U]: ...
    @overload
    def at[E, U](self: FieldRef[M, E], field: _Inside[E, U]) -> FieldRef[M, U]: ...
    def at(self, field: _Inside[Any, Any]) -> FieldRef[M, Any]:
        """Step into an embedded model: `Note.author.at(Author.name)`.

        In a union, the field says which variant is meant: `Order.payment.at(Card.last4)`.
        """
        from .meta import nest

        return nest(self, cast("FieldRef[Any, Any]", field))

    def __bool__(self) -> NoReturn:
        raise TypeError("A field reference has no truth value")

    def __str__(self) -> str:
        return f"{self.model.__name__}.{'.'.join(self.path)}"


class Attr[T]:
    """Persisted field of type `T`."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    @overload
    def __get__[M](self, instance: None, owner: type[M]) -> FieldRef[M, T]: ...
    @overload
    def __get__(self, instance: object, owner: type[Any] | None = None) -> T: ...
    def __get__(self, instance: object | None, owner: type[Any] | None = None) -> Any:
        # Without a runtime `__set__` this is a non-data descriptor: on an instance the value
        # in `__dict__` wins, so only class-level access gets here.
        if instance is not None or owner is None:
            raise AttributeError(self.name)
        if "__odeem_fields_ready__" not in owner.__dict__:
            # Pydantic calls `getattr(cls, field)` to look for defaults while building a
            # subclass; it must not mistake the reference for a default.
            raise AttributeError(self.name)
        return FieldRef(owner, (self.name,))

    if TYPE_CHECKING:
        # For type checkers only: types `__init__` and assignment.
        def __set__(self, instance: object, value: T) -> None: ...

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        args = get_args(source)
        if not args:
            raise TypeError("Attr needs a type: Attr[str]")
        return handler.generate_schema(args[0])


def default[T](value: T) -> Attr[T]:
    """Default value of an `Attr`, with its type checked statically."""
    return cast("Attr[T]", Field(default=value))


def default_factory[T](factory: type[T]) -> Attr[T]:
    """Default of an `Attr` built for each instance: `default_factory(list[str])`."""
    return cast("Attr[T]", Field(default_factory=factory))
