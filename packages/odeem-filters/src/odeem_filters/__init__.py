"""Filters for external input: a JSON document that any client can send, in any language.

```json
{"where": {"open": true, "created_at": {"gte": "2026-01-01T00:00:00Z"}}, "sort": ["-created_at"]}
```

The fields, operators and orders that a class declares are all a client can ask for.
"""

from __future__ import annotations

import annotationlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from types import GenericAlias, MethodType
from typing import Annotated, Any, ClassVar, Literal, TypedDict, Union, cast, get_args

import bson
from annotated_types import MaxLen
from bson import ObjectId
from odeem import FieldRef, Model, OdeemContext, Page, metadata
from odeem.codec import encode
from odeem.context import CODEC
from odeem.errors import InvalidQueryError, InvalidValueError, OdeemError
from odeem.fields import Expr, Logical, Order
from odeem.meta import annotate, embedded_in, is_nullable, operand_type, owner_of, unwrap
from odeem.pages import sort_keys
from odeem.query import Find
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema, from_json

__all__ = ["Filters", "InvalidFilterError", "PagedFilters", "filter_by", "sort_by"]

_OPERATORS = {
    "eq": "eq",
    "ne": "ne",
    "gt": "gt",
    "gte": "gte",
    "lt": "lt",
    "lte": "lte",
    "in_": "in",
    "contains": "contains",
}
_RANGES = frozenset({"gt", "gte", "lt", "lte"})
_GROUPS = frozenset({"and", "or", "not"})
_MAX_VALUES = 100


class InvalidFilterError(OdeemError):
    """A filter declaration is not compatible with its source model."""


@dataclass(frozen=True, slots=True)
class _Filter:
    conditions: tuple[Callable[[Any], Expr[Any]], ...]
    name: str | None
    max_values: int | None


@dataclass(frozen=True, slots=True)
class _Sort:
    orders: tuple[Order[Any], ...]
    max_orders: int


@dataclass(frozen=True, slots=True)
class _Field:
    """A field a client can name: how each operator is built, and the type of its value."""

    builds: dict[str, Callable[[Any], Expr[Any]]]
    types: dict[str, Any]


def filter_by(
    *conditions: Callable[[Any], Expr[Any]],
    name: str | None = None,
    max_values: int | None = None,
) -> _Filter:
    """Conditions over one field that a client may use: `filter_by(Note.title.eq, Note.title.in_)`.

    The client calls the field like the attribute, or `name` if given. `max_values` limits how
    many values `in` accepts, 100 by default.
    """
    return _Filter(conditions, name, max_values)


def sort_by(*orders: Order[Any], max_orders: int = 1) -> list[str]:
    """Orders that a client may ask for. The first one applies when it asks for none.

    `Note.created_at.desc()` is requested as `-created_at`. With `max_orders`, a client may
    combine that many.
    """
    return cast("list[str]", _Sort(orders, max_orders))


class Filters[M: Model](BaseModel):
    """What a client may filter and sort `M` by, declared field by field.

    It is a Pydantic model of the JSON document that the client sends, so
    `model_json_schema()` describes it to any language. Values are converted by the type of the
    field, and anything not declared is rejected.
    """

    model_config = ConfigDict(extra="forbid", ignored_types=(_Filter, _Sort))

    max_conditions: ClassVar[int] = 20
    """Conditions that a document may have in total."""
    max_depth: ClassVar[int] = 3
    """Levels of `and`, `or` and `not` that a document may nest. With 0, there are none."""

    __odeem_source__: ClassVar[type[Model] | None] = None
    __odeem_fields__: ClassVar[dict[str, _Field]] = {}
    __odeem_orders__: ClassVar[dict[str, Order[Any]]] = {}

    where: dict[str, Any] = Field(default_factory=dict[str, Any])
    sort: list[str] = Field(default_factory=list[str], max_length=0)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for base in cls.__bases__:
            args = getattr(base, "__pydantic_generic_metadata__", {}).get("args", ())
            if args and isinstance(args[0], type) and issubclass(args[0], Model):
                cls.__odeem_source__ = args[0]
        if cls.__odeem_source__ is not None:
            _bind(cls, cls.__odeem_source__)
        elif any(isinstance(value, (_Filter, _Sort)) for value in cls.__dict__.values()):
            raise InvalidFilterError(f"{cls.__name__}: needs a model, as in Filters[Note]")

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        if cls.model_config.get("extra") != "forbid":
            raise InvalidFilterError(f"{cls.__name__}: filters always forbid unknown parameters")

    def predicates(self) -> tuple[Expr[M], ...]:
        """Conditions that were sent, for `where()`. All of them must be met."""
        cls = type(self)
        return tuple(
            _build(cast("type[M]", cls.__odeem_source__), cls.__odeem_fields__, self.where)
        )

    def apply[R: BaseModel](self, query: Find[M, R]) -> Find[M, R]:
        """Narrow the query, and sort it after the order it already has.

        Conditions are added with `$and`, so they never widen what the query already restricts.
        """
        orders = type(self).__odeem_orders__
        return query.where(*self.predicates()).sort(*(orders[name] for name in self.sort))


class PagedFilters[M: Model](Filters[M]):
    """Filters with the parameters of `Find.page()`. Redeclare `size` to change its limits."""

    size: Annotated[int, Field(ge=1, le=100)] = 20
    after: str | None = None

    async def page[R: BaseModel](
        self, query: Find[M, R], *, using: OdeemContext | None = None
    ) -> Page[R]:
        """Apply the filters to `query`, and return the page the client asked for."""
        return await self.apply(query).page(self.size, self.after, using=using)


# --------------------------------------------------------------------------- execution


def _build(
    source: type[Any], fields: Mapping[str, _Field], where: Mapping[str, Any]
) -> list[Expr[Any]]:
    result: list[Expr[Any]] = []
    for name, value in where.items():
        if name == "not":
            result.append(~_all(source, _build(source, fields, value)))
        elif name == "or":
            groups = tuple(_all(source, _build(source, fields, item)) for item in value)
            result.append(Logical(source, "$or", groups) if len(groups) > 1 else groups[0])
        elif name == "and":
            for item in value:
                result += _build(source, fields, item)
        else:
            builds = fields[name].builds
            result += [builds[operator](operand) for operator, operand in value.items()]
    return result


def _all(source: type[Any], items: list[Expr[Any]]) -> Expr[Any]:
    return items[0] if len(items) == 1 else Logical(source, "$and", tuple(items))


def _limits(max_conditions: int, max_depth: int) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def count(where: dict[str, Any], depth: int) -> int:
        if depth > max_depth:
            raise ValueError(f"No more than {max_depth} nested levels are allowed")
        total = 0
        for name, value in where.items():
            if name not in _GROUPS:
                if not value:
                    raise ValueError(f"{name} has no condition")
                total += len(value)
                continue
            for item in (value,) if name == "not" else value:
                if not item:
                    # It would match everything, which `or` and `not` turn into a surprise.
                    raise ValueError(f"A group inside {name} is empty")
                total += count(item, depth + 1)
        return total

    def check(where: dict[str, Any]) -> dict[str, Any]:
        if count(where, 0) > max_conditions:
            raise ValueError(f"No more than {max_conditions} conditions are allowed")
        return where

    return check


def _from_text(value: Any) -> Any:
    """In a query string, `where` is the same JSON as text."""
    return from_json(value, allow_inf_nan=False) if isinstance(value, str) else value


class _Equality:
    """`{"open": true}` is short for `{"open": {"eq": true}}`."""

    @staticmethod
    def __get_pydantic_core_schema__(source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        return core_schema.no_info_before_validator_function(
            lambda value: value if isinstance(value, dict) else {"eq": value}, handler(source)
        )

    @staticmethod
    def __get_pydantic_json_schema__(
        schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        full = handler(schema)
        value = dict(handler.resolve_ref_schema(full)["properties"]["eq"])
        value.pop("title", None)
        # An object is always read as operators.
        return full if value.get("type") == "object" else {"anyOf": [value, full]}


def _distinct(names: list[str]) -> list[str]:
    if len({name.removeprefix("-") for name in names}) != len(names):
        raise ValueError("A field is repeated")
    return names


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


# --------------------------------------------------------------------------- declaration


def _bind(cls: type[Filters[Any]], source: type[Model]) -> None:
    declared = {k: v for k, v in cls.__dict__.items() if isinstance(v, (_Filter, _Sort))}
    try:
        annotations = annotationlib.get_annotations(cls, eval_str=True)
    except NameError as error:
        raise InvalidFilterError(f"{cls.__name__}: unresolved type ({error})") from error
    for name in annotations:
        if name in declared:
            raise InvalidFilterError(
                f"{cls.__name__}.{name}: takes no annotation, its type is that of the field"
            )
        if name in Filters.model_fields:
            raise InvalidFilterError(f"{cls.__name__}.{name}: reserved name")
    fields = dict(cls.__odeem_fields__)
    for attribute, value in declared.items():
        where = f"{cls.__name__}.{attribute}"
        if isinstance(value, _Sort):
            if attribute != "sort":
                raise InvalidFilterError(f"{where}: the attribute of sort_by() must be sort")
            cls.__odeem_orders__ = orders = _choices(where, cls, source, value)
            choice = cast("Any", Literal)[tuple(orders)]
            annotations["sort"] = annotate(
                GenericAlias(list, (choice,)),
                (
                    Field(
                        min_length=1,
                        max_length=value.max_orders,
                        json_schema_extra={"uniqueItems": True},
                    ),
                    AfterValidator(_distinct),
                ),
            )
            cls.sort = [next(iter(orders))]
            continue
        if hasattr(PagedFilters, attribute) or attribute in PagedFilters.model_fields:
            raise InvalidFilterError(f"{where}: reserved name, use another attribute and name=")
        name = attribute if value.name is None else value.name
        if name in _GROUPS:
            raise InvalidFilterError(f"{where}: {name} is reserved for groups of conditions")
        delattr(cls, attribute)
        fields[name] = _field(where, source, value)
    cls.__odeem_fields__ = fields
    annotations["where"] = annotate(
        _document(cls, fields),
        (BeforeValidator(_from_text), AfterValidator(_limits(cls.max_conditions, cls.max_depth))),
    )
    cls.where = Field(default_factory=dict[str, Any])
    cls.__annotations__ = annotations


def _document(cls: type[Filters[Any]], fields: dict[str, _Field]) -> Any:
    """Type of `where`. Dictionaries, so only what was sent is there."""
    types: dict[str, Any] = {}
    for name, field in fields.items():
        title = "".join(part.capitalize() for part in name.split("_"))
        types[name] = _typed_dict(cls, f"{cls.__name__}{title}", field.types, {"minProperties": 1})
        if "eq" in field.types:
            types[name] = annotate(types[name], (_Equality,))
    document = _typed_dict(cls, f"{cls.__name__}Where", types, {})
    document.__doc__ = "Conditions by field. All of them must be met."
    if cls.max_depth > 0:
        # It refers to itself, so the groups are added once it exists.
        groups = annotate(GenericAlias(list, (document,)), (Field(min_length=1),))
        types |= {"and": groups, "or": groups, "not": document}
        document.__annotations__ = types
        document.__optional_keys__ = frozenset(types)
    return document


def _typed_dict(cls: type[Any], name: str, types: dict[str, Any], schema: dict[str, Any]) -> Any:
    result: Any = cast("Any", TypedDict)(name, types, total=False)
    result.__module__ = cls.__module__
    result.__pydantic_config__ = ConfigDict(extra="forbid", json_schema_extra=schema)
    return result


def _field(where: str, source: type[Model], declared: _Filter) -> _Field:
    """The operators of a filter, each with the type of its values: that of the field."""
    if not declared.conditions:
        raise InvalidFilterError(f"{where}: filter_by() needs at least one condition")
    builds: dict[str, Callable[[Any], Expr[Any]]] = {}
    types: dict[str, Any] = {}
    refs: set[FieldRef[Any, Any]] = set()
    for build in declared.conditions:
        ref = build.__self__ if isinstance(build, MethodType) else None
        operator = _OPERATORS.get(getattr(build, "__name__", ""))
        if not isinstance(ref, FieldRef) or operator is None:
            raise InvalidFilterError(
                f"{where}: filter_by() takes conditions, such as Model.field.eq"
            )
        refs.add(ref)
        if operator in builds:
            raise InvalidFilterError(f"{where}: {operator} is repeated")
        _check_field(where, source, ref)
        builds[operator] = build
        types[operator] = _operand(where, ref, operator, declared.max_values)
    if len(refs) > 1:
        raise InvalidFilterError(f"{where}: the conditions must be over the same field")
    if declared.max_values is not None and "in" not in builds:
        raise InvalidFilterError(f"{where}: max_values is only for in_")
    return _Field(builds, types)


def _operand(where: str, ref: FieldRef[Any, Any], operator: str, max_values: int | None) -> Any:
    try:
        expected = operand_type(*owner_of(ref), item=operator == "contains")
    except InvalidQueryError as error:
        raise InvalidFilterError(f"{where}: {error}") from None
    if embedded_in(expected) is not None:
        raise InvalidFilterError(f"{where}: filter by a field of the embedded model instead")
    base, kept = unwrap(expected)
    if operator in _RANGES and is_nullable(base):
        rest = tuple(a for a in get_args(base) if a is not type(None))
        expected = annotate(Union[rest], kept)  # noqa: UP007 - dynamic union
    if operator == "in":
        expected = annotate(
            GenericAlias(list, (expected,)),
            (MaxLen(_MAX_VALUES if max_values is None else max_values),),
        )
    return annotate(expected, (AfterValidator(_storable),))


def _choices(
    where: str, cls: type[Filters[Any]], source: type[Model], sort: _Sort
) -> dict[str, Order[Any]]:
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
    if not choices or sort.max_orders < 1:
        raise InvalidFilterError(f"{where}: sort_by() needs at least one order")
    return choices


def _check_field(where: str, source: type[Model], ref: FieldRef[Any, Any]) -> None:
    if not issubclass(source, ref.model):
        raise InvalidFilterError(f"{where}: {ref} does not belong to {source.__name__}")
    for size in range(1, len(ref.path) + 1):
        model, name = owner_of(replace(ref, path=ref.path[:size]))
        if metadata(model)[name].internal:
            # Even without returning it, filtering or sorting by a value reveals it.
            raise InvalidFilterError(f"{where}: {ref} is internal")
