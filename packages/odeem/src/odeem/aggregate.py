"""Aggregations: typed groups, and pipelines written by hand that keep the filter and the scope."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from functools import cache
from typing import TYPE_CHECKING, Any, ClassVar, Literal, get_args, get_origin
from uuid import UUID

from bson import Decimal128, Int64, ObjectId
from pydantic import BaseModel, TypeAdapter
from pydantic.errors import PydanticInvalidForJsonSchema
from pymongo.errors import OperationFailure

from .codec import _decode_plain, decode, encode, validate_decoded
from .context import CODEC, OdeemContext, Scope, operation
from .contracts import Contract, _compatible
from .errors import (
    InvalidModelError,
    InvalidQueryError,
    MultipleResultsError,
    NotFoundError,
    StoredTypeError,
)
from .fields import Expr, FieldRef, Order, Reduction
from .meta import (
    embedded_models,
    exactly,
    is_nullable,
    is_union,
    known_kinds,
    metadata,
    model_of,
    operand_type,
    options,
    owner_of,
    resolve,
    steps,
    unknown_kind,
    unwrap,
)
from .model import Embedded, Model
from .refs import Ref

if TYPE_CHECKING:
    from .query import Find

type Document = dict[str, Any]

_NUMBERS = (int, float, Decimal)
_MANY = (list, tuple, set, frozenset, dict)
_WRITES = frozenset({"$out", "$merge"})
_NULLS = ("null", "missing")

_BSON: dict[Any, tuple[str, ...]] = {
    int: ("int", "long"),
    float: ("double", "int", "long"),
    Decimal: ("decimal",),
    bool: ("bool",),
    str: ("string",),
    bytes: ("binData",),
    UUID: ("binData",),
    ObjectId: ("objectId",),
    datetime: ("date",),
}
"""Types in MongoDB that are accepted for each type of a model."""

_JSON = {"string": str, "integer": int, "number": float, "boolean": bool}

_READ: dict[type, str] = {
    type(None): "null",
    int: "int",
    Int64: "long",
    float: "double",
    Decimal128: "decimal",
    bool: "bool",
    str: "string",
    bytes: "binData",
    UUID: "binData",
    ObjectId: "objectId",
    datetime: "date",
    dict: "object",
    list: "array",
}
"""Name in MongoDB of the type of a value that PyMongo returns."""


# --------------------------------------------------------------------------- declaration


class Group[M: Model](Embedded):
    """Result of grouping documents of `M`, and how to obtain each of its fields.

        class AuthorStats(Group[Article]):
            author: Attr[str] = Article.author.key()
            articles: Attr[int] = count()
            views: Attr[int] = Article.views.sum()

    Without a `key()` there is a single group with everything. `unwind=` names a list: its items
    are grouped instead of the documents, so a document counts once for each item it has.
    """

    __odeem_source__: ClassVar[type[Model] | None] = None
    __odeem_unwind__: ClassVar[FieldRef[Any, Any] | None] = None
    __odeem_internal__: ClassVar[bool] = False
    __odeem_reductions__: ClassVar[Mapping[str, Reduction]] = {}

    def __init_subclass__(
        cls, *, unwind: FieldRef[Any, Any] | None = None, internal: bool = False, **kwargs: Any
    ) -> None:
        super().__init_subclass__(**kwargs)
        for base in cls.__bases__:
            args = getattr(base, "__pydantic_generic_metadata__", {}).get("args", ())
            if args and isinstance(args[0], type) and issubclass(args[0], Model):
                cls.__odeem_source__ = args[0]
        if unwind is not None:
            cls.__odeem_unwind__ = unwind
        cls.__odeem_internal__ = internal or cls.__odeem_internal__
        own = {name: value for name, value in vars(cls).items() if isinstance(value, Reduction)}
        for name in own:
            # Pydantic would take it as the default value: every field of a result is required.
            delattr(cls, name)
        cls.__odeem_reductions__ = {**cls.__odeem_reductions__, **own}

    @classmethod
    def __pydantic_on_complete__(cls) -> None:
        super().__pydantic_on_complete__()
        if cls.__odeem_source__ is not None and cls.model_fields:
            _stages(cls)  # Fails at class definition, with no connection.


def _many(tp: Any) -> bool:
    """Whether the value, or an alternative of its union, is a list, a dict, etc."""
    base, _ = unwrap(tp)
    return any(
        (get_origin(b := unwrap(o)[0]) or b) in _MANY
        for o in (options(base) if is_union(base) else (base,))
    )


def _reach(group: type[Group[Any]], where: str, ref: FieldRef[Any, Any]) -> str:
    """BSON path of a field of the source, if every value of it can be reached from the group."""
    source = group.__odeem_source__
    assert source is not None
    if not issubclass(source, ref.model):
        raise InvalidModelError(f"{where}: {ref} does not belong to {source.__name__}")
    unwound = group.__odeem_unwind__
    path = steps(ref)
    for position, step in enumerate(path, 1):
        if step.field.internal and not group.__odeem_internal__:
            raise InvalidModelError(
                f"{where}: {ref} is internal; pass internal=True if this is deliberate"
            )
        # MongoDB would not fail: `$sum` gives 0 for what it finds through a list.
        inside = unwound is None or ref.path[:position] != unwound.path
        if inside and _many(step.field.annotation):
            raise InvalidModelError(
                f"{where}: {ref} is in a list or a dict; only the items of the list in unwind= "
                "can be grouped"
            )
    return resolve(ref)[1]


def _operand(where: str, ref: FieldRef[Any, Any]) -> Any:
    """Type of each value, which is the item for the list that is unwound."""
    owner, name = owner_of(ref)
    tp = operand_type(owner, name, item=_many(metadata(owner)[name].annotation))
    if _many(tp) or embedded_models(tp):
        raise InvalidModelError(f"{where}: {ref} is not a single value; use at() to choose one")
    return tp


def _without_none(tp: Any) -> list[Any]:
    base, _ = unwrap(tp)
    return options(base) if is_union(base) else [base]


# --------------------------------------------------------------------------- stored types


def _scalars(where: str, tp: Any) -> Iterator[Any]:
    """Types of `_BSON` that the values of a type are stored as, without counting null."""
    base, _ = unwrap(tp)
    while hasattr(base, "__supertype__"):  # A `NewType`.
        base, _ = unwrap(base.__supertype__)
    if is_union(base):
        for option in options(base):
            yield from _scalars(where, option)
    elif base in _BSON:
        yield base
    elif get_origin(base) is Literal:
        values = (v.value if isinstance(v, Enum) else v for v in get_args(base))
        yield from (type(v) for v in values if v is not None)
    elif isinstance(base, type) and issubclass(base, Enum):
        yield from (type(member.value) for member in base)
    elif get_origin(base) is Ref:
        yield from _scalars(where, metadata(get_args(base)[0])["id"].annotation)
    elif isinstance(base, type) and (
        known := next((t for t in _BSON if issubclass(base, t)), None)
    ):
        yield known
    else:
        # Such as `EmailStr`, which is not a `str` for Python.
        try:
            name = TypeAdapter(base).json_schema().get("type")
        except PydanticInvalidForJsonSchema:
            name = None
        if name not in _JSON:
            raise InvalidModelError(
                f"{where}: a group does not know how MongoDB stores this type; use aggregate()"
            )
        yield _JSON[name]


def _accepted(where: str, tp: Any) -> tuple[str, ...]:
    """Types in MongoDB of the values of a type, with those of null if it allows it."""
    names: list[str] = []
    for scalar in _scalars(where, tp):
        if scalar not in _BSON:
            raise InvalidModelError(f"{where}: {scalar.__name__} has no BSON type of its own")
        names += _BSON[scalar]
    if is_nullable(unwrap(tp)[0]):
        names += _NULLS
    return tuple(dict.fromkeys(names))


def _is(value: str, accepted: Sequence[str]) -> Document:
    return {"$in": [{"$type": value}, list(accepted)]}


def _require(name: str, value: str, accepted: Sequence[str], then: Any) -> Document:
    """`then`, or an error of the server that `_translate()` understands.

    MongoDB has no operator to fail, so it is asked to convert a text that is not a number.
    """
    wrong = {"$toInt": {"$concat": [f"odeem {name}: ", {"$type": value}]}}
    return {"$cond": [_is(value, accepted), then, wrong]}


type _Parents = list[tuple[str, tuple[str, ...]]]


def _require_parents(name: str, parents: _Parents, then: Any) -> Any:
    for parent, accepted in reversed(parents):
        then = _require(name, parent, accepted, then)
    return then


_FAILURE = re.compile(r"'odeem ([^':]+): (\w+)'")
_LIST = "*"
"""In place of the name of a field, for the list in `unwind=`."""
_OVERFLOW = "="
"""Follows the name of a sum whose total is the one that is wrong."""


def _translate(group: type[Group[Any]], error: OperationFailure) -> StoredTypeError | None:
    if (found := _FAILURE.search(str((error.details or {}).get("errmsg", error)))) is None:
        return None
    name, stored = found.groups()
    if name.endswith(_OVERFLOW):
        name = name.removesuffix(_OVERFLOW)
        added = group.__odeem_reductions__[name].field
        return StoredTypeError(f"{group.__name__}.{name}: the sum of {added} exceeds 64 bits")
    return _stored_type_error(group, name, stored)


def _stored_type_error(group: type[Group[Any]], name: str, found: str) -> StoredTypeError:
    if name == _LIST:
        what = f"{group.__name__}: the list {group.__odeem_unwind__}, or an item of it,"
    else:
        reduction = group.__odeem_reductions__[name]
        what = f"{group.__name__}.{name}: {reduction.field}"
    state = {"missing": "is missing", "null": "is null or missing"}.get(found)
    state = state or f"is stored as {found}"
    return StoredTypeError(f"{what} {state} in some document, and its type does not allow it")


def _parents(group: type[Group[Any]], ref: FieldRef[Any, Any]) -> _Parents:
    """Embedded models on the way to a field, and the types that are accepted for each.

    Only needed if the field may be missing: with a number in place of the model, it is.
    """
    path = steps(ref)
    unwound = () if group.__odeem_unwind__ is None else group.__odeem_unwind__.path
    result: _Parents = []
    optional = ref.optional
    for position, step in enumerate(path[:-1], 1):
        optional = optional or is_nullable(unwrap(step.field.annotation)[0])
        if ref.path != unwound and unwound[:position] == ref.path[:position]:
            continue  # `_unwind()` checks the list and its items.
        name = ".".join(s.field.bson_name for s in path[:position])
        result.append((f"${name}", ("object", *_NULLS) if optional else ("object",)))
    return result


def _unwind(group: type[Group[Any]], ref: FieldRef[Any, Any]) -> list[Document]:
    """Unwind a list, after checking that it is one: MongoDB takes anything else for an item."""
    where = f"{group.__name__}: unwind"
    path = _reach(group, where, ref)
    leaf = resolve(ref)[0]
    lists = _without_none(leaf.annotation)
    if [get_origin(tp) for tp in lists] != [list]:
        raise InvalidModelError(f"{where}= needs a list, and {ref} is not")
    nulls = _NULLS if ref.optional or is_nullable(unwrap(leaf.annotation)[0]) else ()
    stages: list[Document] = []
    if parents := _parents(group, ref):
        # Apart: `$set` would skip the list if one of its parents were an empty list.
        first = parents[0][0]
        stages.append({"$set": {first[1:]: _require_parents(_LIST, parents, first)}})
    value: Any = _require(_LIST, f"${path}", ("array", *nulls), f"${path}")
    if not _items_are_checked(group, ref):
        item = get_args(lists[0])[0]
        accepted: tuple[str, ...]
        if not embedded_models(item):
            accepted = _accepted(where, item)
        else:
            accepted = ("object", *(_NULLS if is_nullable(unwrap(item)[0]) else ()))
        each = {"$map": {"input": f"${path}", "in": _require(_LIST, "$$this", accepted, "$$this")}}
        value = {"$cond": [_is(f"${path}", ("array",)), each, value]}
    return [*stages, {"$set": {path: value}}, {"$unwind": f"${path}"}]


def _items_are_checked(group: type[Group[Any]], unwound: FieldRef[Any, Any]) -> bool:
    """Whether a wrong item would already fail as the operand of a field of the group."""
    if len(unwound.path) > 1:
        return False  # If its parent were a list, MongoDB would find nothing to unwind.
    for item in group.__odeem_reductions__.values():
        ref = item.field
        if ref is None or (item.op == "key" and item.unit is None):
            continue
        if ref.path == unwound.path:
            return True
        inside = ref.path[: len(unwound.path)] == unwound.path
        if (
            inside
            and not ref.optional
            and not is_nullable(unwrap(steps(ref)[-1].field.annotation)[0])
        ):
            return True
    return False


def _reduce(group: type[Group[Any]], name: str, item: Reduction) -> tuple[Any, Any]:
    """Expression in MongoDB, and type of its result."""
    if item.field is None:
        return {"$sum": 1}, int
    where = f"{group.__name__}.{name}"
    ref = item.field
    bare = f"${_reach(group, where, ref)}"
    tp = _operand(where, ref)
    known = _without_none(tp)
    unwound = group.__odeem_unwind__
    if (
        item.op in ("$sum", "$avg")
        and unwound is not None
        and ref.path[: len(unwound.path)] != unwound.path
    ):
        raise InvalidModelError(
            f"{where}: {ref} would be added once for each item of {unwound}; group it without "
            "unwind="
        )
    accepted = _accepted(where, tp)
    if ref.optional:
        accepted = tuple(dict.fromkeys((*accepted, *_NULLS)))
        tp = tp | None
    parents = _parents(group, ref) if "missing" in accepted else []
    if item.op == "key" and item.unit is None:
        # Not checked here, so that MongoDB can use an index: see `_Key`.
        return _require_parents(name, parents, bare), tp
    path = _require_parents(name, parents, _require(name, bare, accepted, bare))
    if item.unit is not None:
        if known != [datetime]:
            raise InvalidModelError(f"{where}: trunc() needs a datetime")
        date: Document = {"date": path, "unit": item.unit, "timezone": item.timezone}
        if item.unit == "week":
            date["startOfWeek"] = "monday"
        return {"$dateTrunc": date}, tp
    if item.op in ("$sum", "$avg"):
        if len(known) != 1 or known[0] not in _NUMBERS:
            raise InvalidModelError(f"{where}: {item.field} is not an int, a float or a Decimal")
        if item.op == "$sum":
            tp = known[0]
        elif known[0] is int:
            tp = float | None if is_nullable(unwrap(tp)[0]) else float
    return {item.op: path}, tp


def _check_type(where: str, declared: Any, expected: Any) -> None:
    left, right = _without_none(declared), _without_none(expected)
    # Null can always be declared: type checkers do not see that an embedded model may be null.
    nulls = is_nullable(unwrap(declared)[0]) or not is_nullable(unwrap(expected)[0])
    if not (
        nulls
        and len(left) == len(right)
        and all(any(_compatible(a, b) for b in right) for a in left)
    ):
        raise InvalidModelError(f"{where}: the declared type does not match its result")


@cache
def _stages(group: type[Group[Any]]) -> tuple[Document, ...]:
    """Stages that turn documents of the source into results. They only depend on the class."""
    if group.__odeem_source__ is None:
        raise InvalidModelError(f"{group.__name__} does not name its model: use Group[Model]")
    meta = metadata(group)
    if not meta.fields:
        raise InvalidModelError(f"{group.__name__} has no fields")
    keys: Document = {}
    values: Document = {}
    shape: Document = {}
    for name, field in meta.fields.items():
        where = f"{group.__name__}.{name}"
        item = group.__odeem_reductions__.get(name)
        if item is None:
            raise InvalidModelError(f"{where}: say how to obtain it, such as key() or count()")
        if field.bson_name == "_id":
            raise InvalidModelError(
                f"{where}: a result cannot be stored as _id, where MongoDB keeps the key"
            )
        expression, expected = _reduce(group, name, item)
        _check_type(where, field.annotation, expected)
        if item.op == "key":
            keys[field.bson_name] = expression
        else:
            values[field.bson_name] = expression
            shape[field.bson_name] = 1
            if item.op == "$sum" and expected is int:
                # Here, so that no filter or order can use a total that was rounded.
                total = f"${field.bson_name}"
                shape[field.bson_name] = _require(name + _OVERFLOW, total, _BSON[int], total)
    identity: Any = None
    if len(keys) == 1:
        ((name, identity),) = keys.items()
        shape = {name: "$_id", **shape}
    elif keys:
        # Otherwise some servers would make two groups, one for null and one for missing.
        optional = {f.bson_name for f in meta.fields.values() if f.nullable}
        identity = {k: {"$ifNull": [v, None]} if k in optional else v for k, v in keys.items()}
        shape = {name: f"$_id.{name}" for name in keys} | shape
    unwound = group.__odeem_unwind__
    return (
        *([] if unwound is None else _unwind(group, unwound)),
        {"$group": {"_id": identity, **values}},
        {"$project": {"_id": 0, **shape}},
    )


@dataclass(frozen=True, slots=True)
class _Key:
    """How to check a key of a returned group: Pydantic would convert `"2"` to 2."""

    name: str
    bson_name: str
    accepted: frozenset[type]
    """Types in Python of the values that need nothing else."""
    number: type[int | float | Decimal] | None
    """Type of the numbers that are equal to one of another type, and so share its group."""

    def check(self, group: type[Group[Any]], documents: list[Document]) -> None:
        name, accepted = self.bson_name, self.accepted
        for document in documents:
            value = document.get(name)  # Missing is the same as null.
            if type(value) in accepted:
                continue
            if self.number is None or not _converts(self.number, value):
                found = _READ.get(type(value), type(value).__name__)
                raise _stored_type_error(group, self.name, found)


def _converts(kind: type[int | float | Decimal], value: Any) -> bool:
    """Whether a number is the same after converting it: two groups must not get one key."""
    if type(value) not in (int, Int64, float, Decimal128):
        return False
    number = value.to_decimal() if isinstance(value, Decimal128) else value
    try:
        # Pydantic goes through the text of a `float` to get a `Decimal`.
        return bool(kind(str(number) if kind is Decimal else number) == number)
    except ValueError, OverflowError, InvalidOperation:
        return False


@cache
def _keys(group: type[Group[Any]]) -> tuple[_Key, ...]:
    result = []
    for name, field in metadata(group).fields.items():
        item = group.__odeem_reductions__[name]
        if item.op != "key" or item.unit is not None or item.field is None:
            continue
        where = f"{group.__name__}.{name}"
        tp = _operand(where, item.field)
        numbers = [t for t in dict.fromkeys(_scalars(where, tp)) if t in _NUMBERS]
        names = {*_accepted(where, tp), *(_NULLS if item.field.optional else ())}
        number = numbers[0] if len(numbers) == 1 else None
        accepted = {t for t, bson_type in _READ.items() if bson_type in names}
        if number is float:
            accepted.discard(Int64)  # A `float` may not have all of its digits.
        result.append(_Key(name, field.bson_name, frozenset(accepted), number))
    return tuple(result)


# --------------------------------------------------------------------------- execution


@dataclass(frozen=True, slots=True)
class AggregateCommand:
    collection: str
    pipeline: tuple[Document, ...]


@dataclass(frozen=True, slots=True)
class _Runnable[R: BaseModel]:
    """What typed groups and pipelines written by hand have in common."""

    find: Find[Any, Any]
    result: type[R]

    def compile(self) -> AggregateCommand:
        """Command that will be sent. Pure: needs no context or connection."""
        raise NotImplementedError

    def _command(self) -> AggregateCommand:
        """The same as `compile()`, but nobody may change it."""
        return self.compile()

    def _name(self) -> str:
        return self.result.__name__

    def _load(self, documents: list[Document]) -> list[R]:
        raise NotImplementedError

    async def _fetch(self, command: AggregateCommand, using: OdeemContext | None) -> list[R]:
        async with operation(using) as scope:
            await self._reject_unknown(scope, command)
            documents = await self._run(scope, command)
        return self._load(documents)

    async def _reject_unknown(self, scope: Scope, command: AggregateCommand) -> None:
        """Fail if the query chooses a document of a kind that its base model does not know."""
        if self.find.unknown or (known := known_kinds(self.find.model)) is None:
            return
        name, kinds = known
        unknown = {"$nor": [{name: exactly({"$in": kinds})}]}
        stages = [*_source_stages(self.find, any_kind=True), {"$match": unknown}, {"$limit": 1}]
        found = AggregateCommand(command.collection, (*stages, {"$project": {"_id": 1}}))
        if await _Runnable._run(self, scope, found):
            raise unknown_kind(self.find.model)

    async def _run(self, scope: Scope, command: AggregateCommand) -> list[Document]:
        cursor = await scope.collection(command.collection).aggregate(
            list(command.pipeline), session=scope.session
        )
        async with cursor:
            return await cursor.to_list()

    async def to_list(self, *, using: OdeemContext | None = None) -> list[R]:
        """Run the aggregation and load every result."""
        return await self._fetch(self._command(), using)

    async def one_or_none(self, *, using: OdeemContext | None = None) -> R | None:
        """The only result, or `None`. Fails if there is more than one."""
        command = self._command()
        rows = await self._fetch(
            replace(command, pipeline=(*command.pipeline, {"$limit": 2})), using
        )
        if len(rows) > 1:
            raise MultipleResultsError(f"{self._name()}: more than one result")
        return rows[0] if rows else None

    async def one(self, *, using: OdeemContext | None = None) -> R:
        """The only result. Raises `NotFoundError` if there is none, and fails if there are more."""
        row = await self.one_or_none(using=using)
        if row is None:
            raise NotFoundError(f"{self._name()}: no results")
        return row

    async def explain(self, *, using: OdeemContext | None = None) -> Document:
        """Plan the server actually chooses. Use `compile()` to see only the command."""
        command = self.compile()
        async with operation(using) as scope:
            return await scope.context.database.command(
                "explain",
                {
                    "aggregate": command.collection,
                    "pipeline": list(command.pipeline),
                    "cursor": {},
                },
                verbosity="queryPlanner",
                codec_options=CODEC,
                session=scope.session,
            )


def _source_stages(find: Find[Any, Any], any_kind: bool = False) -> list[Document]:
    """The query that chooses the documents, as the first stages."""
    if issubclass(find.result, Contract):
        raise InvalidQueryError("select() does not apply to an aggregation")
    from .query import _known_filter

    command = find.compile()
    chosen = _known_filter(find.model, command.filter, any_kind or find.unknown)
    stages: list[Document] = [{"$match": chosen}] if chosen else []
    return stages + _tail(command.sort, command.skip, command.limit)


def _tail(sort: Sequence[tuple[str, int]], skip: int, limit: int) -> list[Document]:
    stages: list[Document] = []
    if sort:
        stages.append({"$sort": dict(sort)})
    if skip:
        stages.append({"$skip": skip})
    if limit:
        stages.append({"$limit": limit})
    return stages


@dataclass(frozen=True, slots=True)
class Grouped[G: Group[Any]](_Runnable[G]):
    """Immutable aggregation: each method returns a new one. See `Find.group()`."""

    predicates: tuple[Expr[G], ...] = ()
    order: tuple[Order[G], ...] = ()
    skipped: int = 0
    limited: int = 0

    def where(self, *exprs: Expr[G]) -> Grouped[G]:
        """Add conditions that the groups must meet. All of them must match."""
        from .query import _add_predicates

        return replace(self, predicates=_add_predicates(self.result, self.predicates, exprs))

    def sort(self, *order: Order[G]) -> Grouped[G]:
        """Sort the groups, which otherwise have no order."""
        from .query import _own

        for item in order:
            _own(self.result, item.model, "The sort order")
        return replace(self, order=(*self.order, *order))

    def skip(self, count: int) -> Grouped[G]:
        """Skip the first `count` groups."""
        if count < 0:
            raise InvalidQueryError("skip() does not accept negative values")
        return replace(self, skipped=count)

    def limit(self, count: int) -> Grouped[G]:
        """Return at most `count` groups."""
        if count < 1:
            raise InvalidQueryError("limit() must be at least 1")
        return replace(self, limited=count)

    def compile(self) -> AggregateCommand:
        """Command that will be sent. Pure: needs no context or connection."""
        command = self._command()
        # `encode` copies: a change in the command must not reach the stages of the class.
        return replace(command, pipeline=tuple(encode(s) for s in command.pipeline))

    def _command(self) -> AggregateCommand:
        from .query import conjunction

        stages = [*_source_stages(self.find), *_stages(self.result)]
        if self.predicates:
            stages.append({"$match": conjunction(self.predicates)})
        sort = [(resolve(o.field)[1], o.direction) for o in self.order]
        stages += _tail(sort, self.skipped, self.limited)
        return AggregateCommand(self.find.model.__odeem_collection__, tuple(stages))

    async def _run(self, scope: Scope, command: AggregateCommand) -> list[Document]:
        try:
            return await _Runnable._run(self, scope, command)
        except OperationFailure as error:
            if (wrong := _translate(self.result, error)) is None:
                raise
            raise wrong from error

    def _load(self, documents: list[Document]) -> list[G]:
        result = self.result
        for key in _keys(result):
            key.check(result, documents)
        return [validate_decoded(result, decode(result, d)) for d in documents]


@dataclass(frozen=True, slots=True)
class Pipeline[R: BaseModel](_Runnable[R]):
    """Stages written by hand, after those of a query. See `Find.aggregate()`."""

    stages: tuple[Document, ...]

    def compile(self) -> AggregateCommand:
        """Command that will be sent. Pure: needs no context or connection."""
        # Copied again: a change in the command must not reach the query.
        stages = (*_source_stages(self.find), *_by_hand(self.stages))
        return AggregateCommand(self.find.model.__odeem_collection__, stages)

    def _load(self, documents: list[Document]) -> list[R]:
        result: Any = self.result
        if not issubclass(result, Embedded):
            return [result.model_validate(_decode_plain(d, [])) for d in documents]
        # Not remembered: the stages may have changed them, so `save()` must refuse them.
        if (
            issubclass(result, Model)
            and result.__odeem_root__ is not None
            and result.__odeem_kind__ is None
        ):
            root = result.__odeem_root__
            return [_validate(model_of(root, d), d) for d in documents]
        return [_validate(result, d) for d in documents]


def _validate(model: Any, document: Document) -> Any:
    return validate_decoded(model, decode(model, document))


def group[G: Group[Any]](find: Find[Any, Any], result: type[G]) -> Grouped[G]:
    source = result.__odeem_source__
    if source is None or not issubclass(find.model, source):
        raise InvalidQueryError(f"{result.__name__} is not a group of {find.model.__name__}")
    _stages(result)
    return Grouped(find, result)


def _by_hand(stages: Sequence[Mapping[str, Any]]) -> tuple[Document, ...]:
    """A copy of the stages, encoded, if all of them are allowed."""
    for stage in stages:
        if len(stage) != 1 or not str(next(iter(stage))).startswith("$"):
            raise InvalidQueryError("Each stage is a dict with one key, such as '$match'")
        if not _WRITES.isdisjoint(stage):
            raise InvalidQueryError("aggregate() only reads; use PyMongo for $out and $merge")
        if "$changeStream" in stage:
            raise InvalidQueryError("aggregate() returns a list; use watch() of PyMongo")
    return tuple(encode(stage) for stage in stages)


def pipeline[R: BaseModel](
    find: Find[Any, Any], stages: Sequence[Mapping[str, Any]], result: type[R]
) -> Pipeline[R]:
    if issubclass(result, Contract):
        raise InvalidQueryError("aggregate() returns a model or a BaseModel, not a contract")
    return Pipeline(find, result, _by_hand(stages))
