"""Filters for external input: the declared parameters are all a client can ask for."""

from __future__ import annotations

import annotationlib
from collections.abc import Callable
from dataclasses import dataclass
from types import GenericAlias, MethodType
from typing import Annotated, Any, ClassVar, Literal, Union, cast, get_args

import bson
from annotated_types import MaxLen
from bson import ObjectId
from odeem import FieldRef, Model, NotPersisted, OdeemContext, Page, metadata, omitted
from odeem.codec import encode
from odeem.context import CODEC
from odeem.contracts import OMITTED, compatible
from odeem.errors import InvalidQueryError, InvalidValueError, OdeemError
from odeem.fields import Expr, Marker, Order
from odeem.meta import annotate, embedded_in, is_nullable, operand_type, owner_of, unwrap
from odeem.pages import sort_keys
from odeem.query import Find
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

__all__ = ["Filters", "InvalidFilterError", "PagedFilters", "filter_by", "sort_by"]

_CONDITIONS = frozenset({"eq", "ne", "gt", "gte", "lt", "lte", "in_", "contains"})
_MAX_VALUES = 100


class InvalidFilterError(OdeemError):
    """A filter declaration is not compatible with its source model."""


@dataclass(frozen=True, slots=True)
class _Condition:
    build: Callable[[Any], Expr[Any]]
    max_values: int | None


@dataclass(frozen=True, slots=True)
class _Sort:
    orders: tuple[Order[Any], ...]


def filter_by[T](condition: Callable[[T], Expr[Any]], *, max_values: int | None = None) -> T:
    """Parameter that applies a condition when present: `filter_by(Note.created_at.gte)`.

    `max_values` limits how many values `in_` accepts, 100 by default.
    """
    return cast("T", _Condition(condition, max_values))


def sort_by(*orders: Order[Any]) -> str:
    """Parameter that chooses one of these orders, by default the first.

    `Note.created_at.desc()` is requested as `-created_at`.
    """
    return cast("str", _Sort(orders))


class Filters[M: Model](BaseModel):
    """Conditions and orders over `M` that a client may use, declared one by one.

    Values are converted by the type of the field, as Pydantic does. Unknown parameters are
    rejected, and reading one that was not sent raises `AttributeError`.
    """

    model_config = ConfigDict(extra="forbid", validate_by_name=True, validate_by_alias=True)

    __odeem_source__: ClassVar[type[Model] | None] = None
    __odeem_conditions__: ClassVar[dict[str, Callable[[Any], Expr[Any]]]] = {}
    __odeem_orders__: ClassVar[dict[str, dict[str, Order[Any]]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for base in cls.__bases__:
            args = getattr(base, "__pydantic_generic_metadata__", {}).get("args", ())
            if args and isinstance(args[0], type) and issubclass(args[0], Model):
                cls.__odeem_source__ = args[0]
        if cls.__odeem_source__ is not None:
            _bind(cls, cls.__odeem_source__)

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        if cls.model_config.get("extra") != "forbid":
            raise InvalidFilterError(f"{cls.__name__}: filters always forbid unknown parameters")

    @model_validator(mode="before")
    @classmethod
    def _without_omitted(cls, data: Any) -> Any:
        # Older versions of FastAPI, such as 0.140, send the default of what is missing.
        if isinstance(data, dict) and OMITTED in data.values():
            return {k: v for k, v in data.items() if v is not OMITTED}
        return data

    def model_post_init(self, context: Any, /) -> None:
        for name, value in list(self.__dict__.items()):
            if value is OMITTED:
                object.__delattr__(self, name)

    def predicates(self) -> tuple[Expr[M], ...]:
        """Conditions of the parameters that were sent, for `where()`."""
        values = self.__dict__
        return tuple(
            build(values[name])
            for name, build in type(self).__odeem_conditions__.items()
            if name in values
        )

    def apply[R: BaseModel](self, query: Find[M, R]) -> Find[M, R]:
        """Narrow the query, and sort it after the order it already has.

        Conditions are added with `$and`, so they never widen what the query already restricts.
        """
        orders = [o[getattr(self, name)] for name, o in type(self).__odeem_orders__.items()]
        return query.where(*self.predicates()).sort(*orders)


class PagedFilters[M: Model](Filters[M]):
    """Filters with the parameters of `Find.page()`. Redeclare `size` to change its limits."""

    size: Annotated[int, NotPersisted(), Field(ge=1, le=100)] = 20
    after: Annotated[str | None, NotPersisted()] = None

    async def page[R: BaseModel](
        self, query: Find[M, R], *, using: OdeemContext | None = None
    ) -> Page[R]:
        return await self.apply(query).page(self.size, self.after, using=using)


# --------------------------------------------------------------------------- declaration


def _bind(cls: type[Filters[Any]], source: type[Model]) -> None:
    try:
        declared = annotationlib.get_annotations(cls, eval_str=True)
    except NameError as error:
        raise InvalidFilterError(f"{cls.__name__}: unresolved type ({error})") from error
    conditions = dict(cls.__odeem_conditions__)
    orders = dict(cls.__odeem_orders__)
    bound: dict[str, Any] = {}
    for name, tp in declared.items():
        bound[name] = tp
        if name.startswith("_"):
            continue
        where = f"{cls.__name__}.{name}"
        if callable(getattr(Filters, name, None)) or callable(getattr(PagedFilters, name, None)):
            raise InvalidFilterError(f"{where}: reserved name")
        # A redeclared parameter replaces the inherited one.
        conditions.pop(name, None)
        orders.pop(name, None)
        value = cls.__dict__.get(name)
        if isinstance(value, _Condition):
            bound[name] = _parameter(where, source, tp, value)
            conditions[name] = value.build
            setattr(cls, name, omitted())
        elif isinstance(value, _Sort):
            choices = _choices(where, cls, source, tp, value)
            bound[name] = annotate(cast("Any", Literal)[tuple(choices)], unwrap(tp)[1])
            orders[name] = choices
            setattr(cls, name, next(iter(choices)))
        elif name not in PagedFilters.model_fields and not any(
            isinstance(m, NotPersisted) for m in unwrap(tp)[1]
        ):
            raise InvalidFilterError(
                f"{where} would have no effect: use filter_by() or sort_by(), or mark it with "
                "NotPersisted() if the application reads it"
            )
    if len(orders) > 1:
        raise InvalidFilterError(f"{cls.__name__}: only one parameter can choose the order")
    if declared:
        cls.__annotations__ = bound
    cls.__odeem_conditions__ = conditions
    cls.__odeem_orders__ = orders


def _parameter(where: str, source: type[Model], tp: Any, condition: _Condition) -> Any:
    """Type of the parameter: that of the field, plus the constraints it declares itself."""
    build = condition.build
    ref = build.__self__ if isinstance(build, MethodType) else None
    operator = getattr(build, "__name__", "")
    if not isinstance(ref, FieldRef) or operator not in _CONDITIONS:
        raise InvalidFilterError(f"{where}: filter_by() takes a condition, such as Model.field.eq")
    _check_field(where, source, ref)
    many = operator == "in_"
    if condition.max_values is not None and not many:
        raise InvalidFilterError(f"{where}: max_values is only for in_")
    expected = operand_type(*owner_of(ref), item=operator == "contains")
    declared, own = unwrap(tp)
    if many:
        if getattr(declared, "__origin__", None) is not list:
            raise InvalidFilterError(f"{where}: in_ needs a list")
        declared = get_args(declared)[0]
    base, kept = unwrap(expected)
    if is_nullable(base) and not is_nullable(unwrap(declared)[0]):
        # A query string cannot express null, so the parameter may leave it out.
        rest = tuple(a for a in get_args(base) if a is not type(None))
        base = Union[rest]  # noqa: UP007 - dynamic union
        expected = annotate(base, kept)
    if not compatible(declared, expected):
        raise InvalidFilterError(f"{where}: the type does not match {ref}")
    if embedded_in(expected) is not None:
        raise InvalidFilterError(f"{where}: filter by a field of the embedded model instead")
    limits: tuple[Any, ...] = ()
    if many:
        expected = GenericAlias(list, (expected,))
        limits = (MaxLen(condition.max_values or _MAX_VALUES),)
    extra = tuple(m for m in own if not isinstance(m, Marker) and m not in kept)
    return annotate(expected, (*limits, *extra, AfterValidator(_storable)))


def _choices(
    where: str, cls: type[Filters[Any]], source: type[Model], tp: Any, sort: _Sort
) -> dict[str, Order[Any]]:
    if unwrap(tp)[0] is not str:
        raise InvalidFilterError(f"{where}: sort_by() needs the type str")
    choices: dict[str, Order[Any]] = {}
    for order in sort.orders:
        _check_field(where, source, order.field)
        if issubclass(cls, PagedFilters):
            try:
                sort_keys(source, [order])
            except InvalidQueryError as error:
                raise InvalidFilterError(f"{where}: {error}") from None
        name = ("-" if order.direction < 0 else "") + ".".join(order.field.path)
        if name in choices:
            raise InvalidFilterError(f"{where}: {name} is repeated")
        choices[name] = order
    if not choices:
        raise InvalidFilterError(f"{where}: sort_by() needs at least one order")
    return choices


def _check_field(where: str, source: type[Model], ref: FieldRef[Any, Any]) -> None:
    if not issubclass(source, ref.model):
        raise InvalidFilterError(f"{where}: {ref} does not belong to {source.__name__}")
    for size in range(1, len(ref.path) + 1):
        model, name = owner_of(FieldRef(ref.model, ref.path[:size]))
        if metadata(model)[name].internal:
            # Even without returning it, filtering or sorting by a value reveals it.
            raise InvalidFilterError(f"{where}: {ref} is internal")


def _storable(value: Any) -> Any:
    """Fail as invalid input, and not when the query runs."""
    if type(value) in (str, bool, ObjectId):
        return value
    try:
        # Encoded in full: an integer over 64 bits is only refused here.
        bson.encode({"v": encode(value)}, codec_options=CODEC)
    except InvalidValueError as error:
        raise ValueError(str(error)) from None
    except ArithmeticError:
        raise ValueError("The value is out of the range MongoDB stores") from None
    return value
