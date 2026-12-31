"""Queries and writes: immutable builders, pure compilation and execution."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import cache
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

import bson
from bson.raw_bson import RawBSONDocument
from pydantic import BaseModel, ValidationError
from pymongo import ReadPreference, ReturnDocument
from pymongo.errors import BulkWriteError, DuplicateKeyError, WriteConcernError, WriteError

from .codec import decode, decode_fields, decoders_for, embeds_one, encode, same_bson, utc_ms
from .context import CODEC, OdeemContext, Scope, _active, operation
from .contracts import Contract, materialize, plain
from .errors import (
    ConflictingUpdateError,
    ContextMismatchError,
    ExpiredContextError,
    InvalidContractError,
    InvalidQueryError,
    InvalidValueError,
    MultipleResultsError,
    NotFoundError,
    OdeemError,
    PartialWriteError,
)
from .fields import About, Compare, Expr, FieldRef, Logical, Matches, Order
from .limits import Limits, increment_condition, parent_conditions
from .lists import LIST_OPS, REMOVALS, ListField, ListOp, length_condition, rules_of
from .meta import (
    Place,
    Step,
    Variants,
    exactly,
    has_validators,
    is_nullable,
    kind_condition,
    known_kinds,
    metadata,
    model_of,
    owner_of,
    place,
    query_adapter,
    resolve,
    steps,
    subjects,
    unknown_kind,
    unwrap,
    write_adapter,
)
from .model import Embedded, Model
from .pages import (
    Page,
    SortKey,
    continue_after,
    decode_cursor,
    encode_cursor,
    narrow,
    sort_keys,
    widen,
)
from .state import remember, restore
from .stored import only_known_validation

if TYPE_CHECKING:
    from .aggregate import Group, Grouped, Pipeline
    from .upsert import Upsert

type Document = dict[str, Any]


@dataclass(frozen=True, slots=True)
class FindCommand:
    collection: str
    filter: Document
    projection: Document | None
    sort: tuple[tuple[str, int], ...]
    skip: int
    limit: int


@dataclass(frozen=True, slots=True)
class UpdateCommand:
    collection: str
    filter: Document
    update: Document


@dataclass(frozen=True, slots=True)
class UpdateResult:
    matched: int
    modified: int


# --------------------------------------------------------------------------- compilation


def _check(adapter: Any, value: Any, ref: FieldRef[Any, Any]) -> Any:
    try:
        return adapter.validate_python(value, strict=True)
    except ValidationError as error:
        # Report error codes, not the value: it may be sensitive.
        kinds = ", ".join(sorted({e["type"] for e in error.errors(include_input=False)}))
        raise InvalidValueError(f"{ref}: incompatible value ({kinds})") from None


def _own(model: type[Embedded], ref_model: type[Any], what: object) -> None:
    if not issubclass(model, ref_model):
        raise InvalidQueryError(f"{what} does not belong to {model.__name__}")


def compile_expr(expr: Expr[Any]) -> Document:
    if isinstance(expr, Logical):
        return {expr.op: [compile_expr(e) for e in expr.items]}
    if not isinstance(expr, Compare):
        if isinstance(expr, Matches):
            return _compile_matches(expr)
        raise InvalidQueryError("Expected an Odeem expression")
    _, path = resolve(expr.field)
    owner, name = owner_of(expr.field)
    if expr.op == "contains":
        value = _check(query_adapter(owner, name, item=True), expr.value, expr.field)
        return {path: {"$elemMatch": {"$eq": encode(value)}}}
    adapter = query_adapter(owner, name)
    if expr.op == "$in":
        return {path: {"$in": [encode(_check(adapter, v, expr.field)) for v in expr.value]}}
    # Always an explicit `$eq`: a value is never read as an operator.
    return {path: {expr.op: encode(_check(adapter, expr.value, expr.field))}}


def _compile_matches(expr: Matches[Any]) -> Document:
    """Filter for documents with an embedded value that exists and meets all the conditions."""
    where, found = _conditions_on_one(expr)
    last = len(where.path) - 1
    for position in range(last, -1, -1):
        name, in_list = where.path[position]
        # In a union, only an object has the discriminator.
        alone = position == last and where.kind is None
        if in_list:
            condition: Document = {"$elemMatch": {"$and": found}}
            if alone:
                condition["$not"] = {"$elemMatch": {"$type": "array"}}
            found = [{name: condition}]
        else:
            # The guard goes first. MongoDB looks inside arrays, where two items could meet one
            # condition each.
            guard: Document = {"$type": "object"} if alone else {}
            found = [{name: exactly(guard)}, *[_inside(name, item) for item in found]]
    return found[0] if len(found) == 1 else {"$and": found}


def _conditions_on_one(expr: Matches[Any]) -> tuple[Place, list[Document]]:
    """Where the values are, and what one of them meets, with paths that start in it."""
    where = place(expr.field, subjects(expr.items))
    found = [_about(item, where.models, expr.field) for item in expr.items]
    if where.kind is not None:
        found.insert(0, dict(where.kind))
    return where, found


def _about(
    expr: Expr[Any], models: tuple[type[Embedded], ...], field: FieldRef[Any, Any]
) -> Document:
    """Condition on a value of any of `models`, with the names that they are stored with."""
    first, *others = models
    compiled = compile_expr(_of(expr, first))
    for model in others:
        if not same_bson(compile_expr(_of(expr, model)), compiled):
            raise InvalidQueryError(
                f"{field}: a condition is not the same in {first.__name__} and {model.__name__}; "
                "use the fields of one"
            )
    return compiled


def _of(expr: Expr[Any], model: type[Embedded]) -> Expr[Any]:
    """The same expression about `model`, which may be a subclass with other names."""
    if isinstance(expr, Logical):
        return replace(expr, model=model, items=tuple(_of(item, model) for item in expr.items))
    if expr.model is model or not isinstance(expr, (Compare, Matches)):
        return expr
    return replace(expr, model=model, field=replace(expr.field, model=model))


def _inside(name: str, condition: Document) -> Document:
    """The condition, with its paths starting from `name`."""
    result: Document = {}
    for key, value in condition.items():
        if key[0] == "$":  # An operator that joins several conditions.
            result[key] = [_inside(name, item) for item in value]
        else:
            result[f"{name}.{key}"] = value
    return result


def conjunction(predicates: tuple[Expr[Any], ...]) -> Document:
    """Filter for documents that meet all of `predicates`, of which there is at least one."""
    first, *others = predicates
    return {"$and": [compile_expr(p) for p in predicates]} if others else compile_expr(first)


def _filter(
    model: type[Model],
    predicates: tuple[Expr[Any], ...],
    conditions: Sequence[Document] = (),
    writes: bool = False,
) -> Document:
    """All of `predicates`, and the `conditions` that Odeem adds."""
    if model.__odeem_root__ is not None and (own := kind_condition(model)):
        if writes:  # Reading such a document fails; a write would not notice.
            own = {name: exactly(condition) for name, condition in own.items()}
        conditions = [own, *conditions]
    if len(predicates) + len(conditions) > 1:
        return {"$and": [*[compile_expr(p) for p in predicates], *conditions]}
    if predicates:
        return compile_expr(predicates[0])
    return conditions[0] if conditions else {}


def _known_filter(model: type[Model], compiled: Document, any_kind: bool) -> Document:
    """`compiled`, without the documents of a kind that the base model does not know."""
    if any_kind or (known := known_kinds(model)) is None:
        return compiled
    name, kinds = known
    return {"$and": [compiled, {name: exactly({"$in": kinds})}]}


async def _reject_unknown(
    scope: Scope, query: Update[Any] | Delete[Any], collection: str, sent: Document
) -> None:
    """Fail if a filter of `_known_filter()` leaves out a document because of its kind."""
    if query.unknown or query.model.__odeem_root__ is not query.model:
        return
    wanted, known = sent["$and"]
    unknown = {"$nor": [known]}
    # In the primary: a secondary may not have the document yet.
    documents = scope.collection(collection).with_options(read_preference=ReadPreference.PRIMARY)
    if await documents.find_one({"$and": [wanted, unknown]}, {"_id": 1}, session=scope.session):
        raise unknown_kind(query.model)


def _require_base(model: type[Model]) -> None:
    if model.__odeem_root__ is not model:
        raise InvalidQueryError(f"any_kind() is for a base model with Kind(): {model.__name__}")


def _add_predicates(
    model: type[Embedded], old: tuple[Expr[Any], ...], new: tuple[Expr[Any], ...]
) -> tuple[Expr[Any], ...]:
    for expr in new:
        if not isinstance(expr, Expr):
            raise InvalidQueryError("where() only accepts Odeem field expressions")
        _own(model, expr.model, "The expression")
        _same_model(expr, model)
    return (*old, *new)


def _same_model(expr: Expr[Any], model: type[Embedded]) -> None:
    if isinstance(expr, Logical):
        for item in expr.items:
            _own(model, item.model, "The expression")
            _same_model(item, model)


def _projection(model: type[Embedded], contract: type[Contract[Any]], prefix: str = "") -> Document:
    result: Document = {}
    meta = metadata(model)
    for name in contract.model_fields:
        if name not in meta.fields:
            continue
        path = prefix + meta[name].bson_name
        nested = _nested_contracts(contract.model_fields[name].annotation)
        for inner in nested:
            assert inner.__odeem_source__ is not None
            result |= _projection(inner.__odeem_source__, inner, f"{path}.")
        if not nested:
            result[path] = 1
    if not prefix and "_id" not in result:
        result["_id"] = 0
    return result


def _nested_contracts(tp: Any) -> tuple[type[Contract[Any]], ...]:
    """Contracts inside the type: several only for the variants of a union."""
    base, _ = unwrap(tp)
    if isinstance(base, type) and issubclass(base, Contract):
        return (base,)
    return tuple(dict.fromkeys(c for a in get_args(base) for c in _nested_contracts(a)))


# --------------------------------------------------------------------------- reads


@dataclass(frozen=True, slots=True)
class Find[M: Model, R: BaseModel]:
    """Immutable query: each method returns a new one. See `Model.find()`."""

    model: type[M]
    result: type[R]
    predicates: tuple[Expr[M], ...] = ()
    order: tuple[Order[M], ...] = ()
    skipped: int = 0
    limited: int = 0
    unknown: bool = False

    def where(self, *exprs: Expr[M]) -> Find[M, R]:
        """Add conditions. All of them must match."""
        return replace(self, predicates=_add_predicates(self.model, self.predicates, exprs))

    def sort(self, *order: Order[M]) -> Find[M, R]:
        """Add sort keys after the ones it already has."""
        for item in order:
            _own(self.model, item.model, "The sort order")
        return replace(self, order=(*self.order, *order))

    def skip(self, count: int) -> Find[M, R]:
        """Skip the first `count` results. MongoDB still reads them: prefer `page()`."""
        if count < 0:
            raise InvalidQueryError("skip() does not accept negative values")
        return replace(self, skipped=count)

    def limit(self, count: int) -> Find[M, R]:
        """Return at most `count` results."""
        if count < 1:
            raise InvalidQueryError("limit() must be at least 1")
        return replace(self, limited=count)

    def select[C: Contract[Any]](self, contract: type[C]) -> Find[M, C]:
        """Project to the contract: MongoDB only sends those fields."""
        source = contract.__odeem_source__
        if source is None or not issubclass(self.model, source):
            raise InvalidContractError(
                f"{contract.__name__} is not a contract of {self.model.__name__}"
            )
        return Find(
            self.model,
            contract,
            self.predicates,
            self.order,
            self.skipped,
            self.limited,
            self.unknown,
        )

    def any_kind(self) -> Find[M, R]:
        """Let a base model count, or `select()`, documents of a kind that it does not know."""
        _require_base(self.model)
        return replace(self, unknown=True)

    def group[G: Group[Any]](self, result: type[G]) -> Grouped[G]:
        """Summarize the documents of the query as `result` declares.

        `sort()`, `skip()` and `limit()` apply to the documents before this call, and to the
        groups after it.
        """
        from .aggregate import group

        return group(self, result)

    def aggregate[A: BaseModel](
        self, stages: Sequence[Mapping[str, Any]], result: type[A]
    ) -> Pipeline[A]:
        """Add aggregation stages written by hand, and validate what they return with `result`.

        Stages use MongoDB names and operators and are not checked, so never build them from
        external input.
        """
        from .aggregate import pipeline

        return pipeline(self, stages, result)

    def compile(self) -> FindCommand:
        """Command that will be sent. Pure: needs no context or connection."""
        projection = None
        if issubclass(self.result, Contract):
            projection = _projection(self.model, self.result)
            if not self.unknown and (known := known_kinds(self.model)):
                projection[known[0]] = 1  # Read to reject the unknown ones.
        return FindCommand(
            collection=self.model.__odeem_collection__,
            filter=_filter(self.model, self.predicates),
            projection=projection,
            sort=tuple((resolve(o.field)[1], o.direction) for o in self.order),
            skip=self.skipped,
            limit=self.limited,
        )

    def _readable(self) -> FindCommand:
        if self.unknown and issubclass(self.result, Model):
            raise InvalidQueryError(
                f"{self.model.__name__}: a document of an unknown kind has no class to be loaded "
                "as; use any_kind() with select() or count()"
            )
        return self.compile()

    async def _fetch(self, limit: int, using: OdeemContext | None) -> list[R]:
        command = replace(self._readable(), limit=limit)
        async with operation(using) as scope:
            documents = await _cursor(scope, command).to_list()
        return [_load(self.model, self.result, d, self.unknown) for d in documents]

    async def to_list(self, *, using: OdeemContext | None = None) -> list[R]:
        """Run the query and load every result."""
        if not issubclass(self.result, Model):
            return await self._fetch(self.limited, using)
        command = self._readable()
        async with operation(using) as scope:
            # Many entities may be alive at once: each keeps its BSON, not the decoded document.
            documents = await _cursor(scope, command, raw=True).to_list()
        return cast("list[R]", _load_many(self.result, documents))

    async def one_or_none(self, *, using: OdeemContext | None = None) -> R | None:
        """The only result, or `None`. Fails if there is more than one."""
        limit = min(self.limited, 2) if self.limited else 2
        rows = await self._fetch(limit, using)
        if len(rows) > 1:
            raise MultipleResultsError(f"{self.model.__name__}: more than one result")
        return rows[0] if rows else None

    async def one(self, *, using: OdeemContext | None = None) -> R:
        """The only result. Raises `NotFoundError` if there is none, and fails if there are more."""
        row = await self.one_or_none(using=using)
        if row is None:
            raise NotFoundError(f"{self.model.__name__}: no results")
        return row

    def compile_page(self, size: int, after: str | None = None) -> tuple[FindCommand, ...]:
        """Commands that `page()` will send, in order, until the page is full. Pure.

        There is more than one only when the rest of the order includes null values.
        """
        return self._page(size, after)[0]

    def _page(
        self, size: int, after: str | None
    ) -> tuple[tuple[FindCommand, ...], tuple[SortKey, ...]]:
        if size < 1:
            raise InvalidQueryError("The page size must be at least 1")
        if self.skipped or self.limited:
            raise InvalidQueryError("page() cannot be combined with skip() or limit()")
        base = self._readable()
        keys = sort_keys(self.model, self.order)
        filters = [base.filter]
        if after is not None:
            values = decode_cursor(base.collection, keys, after)
            filters = continue_after(keys, values, base.filter)
        command = replace(
            base,
            projection=None if base.projection is None else widen(base.projection, keys),
            sort=tuple((k.path, k.direction) for k in keys),
            # One more tells whether there is another page.
            limit=size + 1,
        )
        return tuple(replace(command, filter=f) for f in filters), keys

    async def page(
        self, size: int, after: str | None = None, *, using: OdeemContext | None = None
    ) -> Page[R]:
        """Up to `size` results that follow the cursor `after`, which is `Page.next`.

        The identity breaks ties, so documents that do not change are neither repeated nor
        skipped, whatever is inserted or deleted between pages. The cost does not grow with the
        position if an index covers the filter and the order, ending in the identity.
        """
        commands, keys = self._page(size, after)
        projection = self.compile().projection
        documents: list[Document] = []
        async with operation(using) as scope:
            for command in commands:
                missing = command.limit - len(documents)
                documents += await _cursor(scope, replace(command, limit=missing)).to_list()
                if len(documents) > size:
                    break
        more = len(documents) > size
        documents = documents[:size]
        following = None
        if more:
            following = encode_cursor(self.model.__odeem_collection__, keys, documents[-1])
        if projection is not None:
            documents = [narrow(d, projection, keys) for d in documents]
        return Page([_load(self.model, self.result, d, self.unknown) for d in documents], following)

    async def count(self, *, using: OdeemContext | None = None) -> int:
        """Total matching the filter. Ignores `skip` and `limit`: it is the pagination total."""
        command = self.compile()
        known = None if self.unknown else known_kinds(self.model)
        async with operation(using) as scope:
            collection = scope.collection(command.collection)
            if known is None:
                return await collection.count_documents(command.filter, session=scope.session)
            # One pass that counts the known and the unknown kinds apart.
            name, kinds = known
            is_known = {"$in": [f"${name}", {"$literal": kinds}]}
            group = {"$group": {"_id": is_known, "total": {"$sum": 1}}}
            cursor = await collection.aggregate(
                [{"$match": command.filter}, group], session=scope.session
            )
            totals = {row["_id"]: row["total"] for row in await cursor.to_list()}
        if False in totals:
            raise unknown_kind(self.model)
        return cast("int", totals.get(True, 0))

    async def explain(self, *, using: OdeemContext | None = None) -> Document:
        """Plan the server actually chooses. Use `compile()` to see only the command."""
        command = self.compile()
        find: Document = {"find": command.collection, "filter": command.filter}
        if command.projection:
            find["projection"] = command.projection
        if command.sort:
            find["sort"] = dict(command.sort)
        find |= {"skip": command.skip, "limit": command.limit}
        async with operation(using) as scope:
            return await scope.context.database.command(
                "explain",
                find,
                verbosity="queryPlanner",
                codec_options=CODEC,
                session=scope.session,
            )

    @asynccontextmanager
    async def stream(self, *, using: OdeemContext | None = None) -> AsyncGenerator[Rows[R]]:
        """Cursor bound to the scope that opens it; closes with the block or the scope."""
        command = self._readable()
        managed = using is not None and _active.get() is None
        if managed:
            assert using is not None
            scope = Scope(using, None)
        else:
            async with operation(using) as scope:
                pass
        cursor = _cursor(scope, command)
        forget = scope.on_close(cursor.close)
        rows = Rows(self.model, self.result, scope, cursor, managed, self.unknown)
        try:
            yield rows
        finally:
            rows.closed = True
            forget()
            await cursor.close()
            if managed:
                await scope.close(drain=False)


class Rows[R: BaseModel]:
    def __init__(
        self,
        model: type[Model],
        result: type[R],
        scope: Scope,
        cursor: Any,
        managed: bool,
        unknown: bool,
    ) -> None:
        self._model = model
        self._result = result
        self._scope = scope
        self._cursor = cursor
        self._managed = managed
        self._unknown = unknown
        self.closed = False

    def __aiter__(self) -> Rows[R]:
        return self

    async def __anext__(self) -> R:
        self._scope.check()
        if self.closed:
            # The driver could still yield documents it had already buffered.
            raise ExpiredContextError("The cursor is already closed")
        if not self._managed and _active.get() is not self._scope:
            raise ContextMismatchError("The cursor belongs to another scope")
        async with self._scope.track():
            document = await anext(self._cursor)
        return _load(self._model, self._result, document, self._unknown)


def _cursor(scope: Scope, command: FindCommand, *, raw: bool = False) -> Any:
    collection: Any = (scope.raw_collection if raw else scope.collection)(command.collection)
    return collection.find(
        command.filter,
        command.projection,
        sort=list(command.sort) or None,
        skip=command.skip,
        limit=command.limit,
        session=scope.session,
    )


_BLOCK = 20
"""Documents decoded at once: enough to make the call cheap, without decoding a whole list."""


def _load_many[M: Model](model: type[M], documents: list[RawBSONDocument]) -> list[M]:
    """Like `_load()` for entities, from the BSON that each one keeps."""
    loaded: list[M] = []
    # A base model reads each document as its own class: only then is there one to look up.
    root = model.__odeem_root__ if model.__odeem_kind__ is None else None
    for start in range(0, len(documents), _BLOCK):
        # The driver may give views of a whole batch, which would keep it in memory.
        block = [bytes(d.raw) for d in documents[start : start + _BLOCK]]
        decoded: list[Document] = bson.decode_all(b"".join(block), CODEC)
        for document, kept in zip(decoded, block, strict=True):
            if root is not None:
                model = cast("type[M]", model_of(root, document))
            missing: list[str] = []
            entity = _entity(model, document, missing)
            if missing:
                remember(entity, document, filled=True)
            else:
                restore(entity, kept)
            loaded.append(entity)
    return loaded


def _entity[M: Model](model: type[M], document: Mapping[str, Any], missing: list[str]) -> M:
    if only_known_validation(model):
        try:
            data = decode(model, document, missing, lazy=True)
            # Decoding would have dropped the unknown keys that this ignores.
            return model.model_validate(data, extra="ignore")
        except ValidationError:
            # Decoding may still fix it, e.g. a Decimal128 for an integer. If not, it will say why.
            missing.clear()
    return model.model_validate(decode(model, document, missing))


def _load[R: BaseModel](
    model: type[Model], result: type[R], document: Mapping[str, Any], unknown: bool = False
) -> R:
    if (root := model.__odeem_root__) is not None and model.__odeem_kind__ is None and not unknown:
        found = model_of(root, document)
        if result is model:
            model = found
            result = cast("type[R]", model)
    if issubclass(result, Model):
        missing: list[str] = []
        entity = _entity(result, document, missing)
        remember(entity, document, filled=bool(missing))
        return entity
    return cast("R", _reader(model, result)(document))


@cache
def _reader(model: type[Model], result: type[BaseModel]) -> Callable[[Mapping[str, Any]], Any]:
    """How to load a contract. What depends only on the types is resolved once."""
    decoders = decoders_for(model, result)
    repairs = _repairs(result) if issubclass(result, Contract) else ()
    validate = result.model_validate

    def read(document: Mapping[str, Any]) -> Any:
        data = decode_fields(decoders, frozenset(), document, [])
        if repairs:
            _repair(data, repairs)
        return validate(data)

    return read


type _Repairs = tuple[tuple[str, bool, _Repairs | _ByVariant], ...]
"""Field, whether a missing value is null, and the same for what is inside it."""


@dataclass(frozen=True, slots=True)
class _ByVariant:
    """A union projects the paths of all its contracts: each one only wants its own."""

    variants: Variants
    contracts: Mapping[Any, tuple[frozenset[str], _Repairs]]
    """For each model: the fields its contract wants, and what to repair in them."""


@cache
def _repairs(contract: type[Contract[Any]]) -> _Repairs:
    """What projecting paths inside a field changes: MongoDB leaves out the ones that are null."""
    found: list[tuple[str, bool, _Repairs | _ByVariant]] = []
    source = contract.__odeem_source__
    for name, info in contract.model_fields.items():
        nested = _nested_contracts(info.annotation)
        if not nested or source is None:
            continue
        nullable = info.is_required() and is_nullable(unwrap(info.annotation)[0])
        inner: _Repairs | _ByVariant
        if (variants := metadata(source)[name].variants) is None:
            inner = _repairs(nested[0])
        else:
            inner = _ByVariant(
                variants,
                {c.__odeem_source__: (frozenset(c.model_fields), _repairs(c)) for c in nested},
            )
        if nullable or inner:
            found.append((name, nullable, inner))
    return tuple(found)


def _repair(data: Document, repairs: _Repairs) -> None:
    for name, nullable, inner in repairs:
        value = data.get(name)
        if value is None:
            if nullable:
                data[name] = None
        elif inner:
            _repair_inside(value, inner)


def _repair_inside(value: Any, inner: _Repairs | _ByVariant) -> None:
    for item in value if isinstance(value, list) else (value,):
        if not isinstance(item, dict):
            continue
        if not isinstance(inner, _ByVariant):
            _repair(item, inner)
        elif model := inner.variants.model_for(item.get(inner.variants.discriminator)):
            wanted, repairs = inner.contracts[model]
            for key in item.keys() - wanted:
                del item[key]
            _repair(item, repairs)


# --------------------------------------------------------------------------- writes


def _document[E: Model](
    model: type[E], data: E | Contract[E], internal: Mapping[str, Any], now: datetime
) -> Document:
    """Validated document to insert."""
    if isinstance(data, Contract):
        entity = materialize(model, data, now=now, internal=internal)
    elif internal:
        raise InvalidContractError("Internal values can only accompany a contract")
    elif isinstance(data, model):
        # The instance may have changed since it was validated; check before writing.
        entity = _load(model, model, encode(data))
    else:
        raise InvalidContractError(f"Not an entity or a contract of {model.__name__}")
    document: Document = encode(entity)
    return document


async def insert[E: Model](
    model: type[E], data: E | Contract[E], internal: Mapping[str, Any], using: OdeemContext | None
) -> E:
    document = _document(model, data, internal, utc_ms(datetime.now(UTC)))
    async with operation(using) as scope:
        await scope.collection(model.__odeem_collection__).insert_one(
            document, session=scope.session
        )
        # Return what was stored, e.g. with datetimes already in milliseconds.
        saved = _load(model, model, document)
        scope.on_abort(lambda: restore(saved, None))
    return saved


async def insert_many[E: Model](
    model: type[E],
    data: Iterable[E | Contract[E]],
    internal: Mapping[str, Any],
    using: OdeemContext | None,
) -> list[E]:
    now = utc_ms(datetime.now(UTC))
    documents: list[Document] = []
    for index, item in enumerate(data):
        try:
            documents.append(_document(model, item, internal, now))
        except (ValidationError, OdeemError) as error:
            error.add_note(f"In document {index} of insert_many(). Nothing was written.")
            raise
    failed: dict[int, Exception] = {}
    unconfirmed: WriteConcernError | None = None
    async with operation(using) as scope:
        if documents:
            try:
                # Unordered: every document is tried, so the error can tell about all of them.
                await scope.collection(model.__odeem_collection__).insert_many(
                    documents, ordered=False, session=scope.session
                )
            except BulkWriteError as error:
                failed = write_errors({e["index"]: e for e in error.details["writeErrors"]})
                if not failed:
                    raise
                unconfirmed = write_concern_error(error.details)
        # MongoDB aborts a transaction on the first error: nothing remains written.
        aborted = failed and scope.session is not None
        kept = [] if aborted else [d for i, d in enumerate(documents) if i not in failed]
        saved = [_load(model, model, d) for d in kept]
        scope.on_abort(lambda: _forget(saved))
    if failed:
        raise partial_write(model, len(documents), saved, failed, unconfirmed) from unconfirmed
    return saved


def _forget(entities: Iterable[Model]) -> None:
    for entity in entities:
        restore(entity, None)


def write_errors(reported: Mapping[int, Mapping[str, Any]]) -> dict[int, Exception]:
    """Errors by position, each as the write of a single document would have raised it."""
    found: dict[int, Exception] = {}
    for index, item in sorted(reported.items()):
        # `op` is the whole operation: it does not belong in an error.
        details = {k: v for k, v in item.items() if k != "op"}
        kind = DuplicateKeyError if item["code"] == 11000 else WriteError
        found[index] = kind(item["errmsg"], item["code"], details)
    return found


def write_concern_error(details: Mapping[str, Any]) -> WriteConcernError | None:
    """The write concern that was not met, if any. It affects the whole request, not a document."""
    for item in details["writeConcernErrors"]:
        return WriteConcernError(item["errmsg"], item["code"], item)
    return None


def partial_write(
    model: type[Model],
    total: int,
    written: Sequence[Any],
    failed: Mapping[int, Exception],
    unconfirmed: WriteConcernError | None,
) -> PartialWriteError:
    kinds = ", ".join(sorted({type(e).__name__ for e in failed.values()}))
    return PartialWriteError(
        f"{model.__name__}: {len(written)} of {total} documents were written ({kinds}); "
        "`failed` has the error of each one that was rejected"
        + ("" if unconfirmed is None else ". The write concern was not met: they could be lost"),
        written=written,
        failed=failed,
    )


type _Chosen = dict[str, tuple[Variants, tuple[type[Embedded], ...]]]
"""Path of each discriminator, its union, and the variants that an update writes to."""


@cache
def _not_inside(model: type[Embedded], name: str) -> str | None:
    """Why an update cannot write inside an embedded field, or `None` if it can."""
    field = metadata(model)[name]
    if not embeds_one(field):
        return f"an update cannot write inside the items of {name!r}; assign the whole field"
    if has_validators(field.validation_type):
        return f"a partial update does not run the validators of {name!r}; assign the whole field"
    return None


@dataclass(frozen=True, slots=True)
class Assignment:
    op: Literal["$set", "$unset", "$inc"] | ListOp
    field: FieldRef[Any, Any]
    value: Any = None
    limits: Limits | None = None


@dataclass(frozen=True, slots=True)
class Update[M: Model]:
    """Immutable update: each method returns a new one. See `Model.update()`."""

    model: type[M]
    predicates: tuple[Expr[M], ...] = ()
    assignments: tuple[Assignment, ...] = ()
    order: tuple[Order[M], ...] = ()
    unchecked: bool = False
    unknown: bool = False

    def where(self, *exprs: Expr[M]) -> Update[M]:
        """Add conditions. All of them must match, and at least one is required."""
        return replace(self, predicates=_add_predicates(self.model, self.predicates, exprs))

    def sort(self, *order: Order[M]) -> Update[M]:
        """Which document `one_and_return()` picks when several match."""
        for item in order:
            _own(self.model, item.model, "The sort order")
        return replace(self, order=(*self.order, *order))

    def without_model_validators(self) -> Update[M]:
        """Accept that this write does not run the model's `@model_validator`s."""
        return replace(self, unchecked=True)

    def any_kind(self) -> Update[M]:
        """Let a base model update documents of a kind that it does not know."""
        _require_base(self.model)
        return replace(self, unknown=True)

    def _assign(self, item: Assignment) -> Update[M]:
        _own(self.model, item.field.model, item.field)
        return replace(self, assignments=(*self.assignments, item))

    def set[T](self, field: FieldRef[M, T], value: T) -> Update[M]:
        """Assign a value, which is validated with the constraints of the field."""
        return self._assign(Assignment("$set", field, value))

    def inc[N: (int, float)](
        self, field: FieldRef[M, N], value: N, *, limits: Limits | None = None
    ) -> Update[M]:
        """Add `value` to a number in MongoDB.

        If the sum can go past a limit of the field, such as `ge=0`, say what to do: with
        `limits="check"`, a document where it would does not match; with `limits="ignore"` it is
        written, and then it cannot be read.
        """
        return self._assign(Assignment("$inc", field, value, limits))

    def push[E](
        self, field: ListField[M, E], value: E, *, limits: Limits | None = None
    ) -> Update[M]:
        """Add an item at the end of a list, in MongoDB.

        The item is validated. If the list can end up longer than its `max_length`, `limits` says
        what to do, as in `inc()`. A document that stores `null` instead of a list is an error of
        MongoDB, and a missing list starts empty.
        """
        return self._assign(Assignment("$push", field, value, limits))

    def add_to_set[E](
        self, field: ListField[M, E], value: E, *, limits: Limits | None = None
    ) -> Update[M]:
        """Like `push()`, but only if the list has no equal item.

        An embedded model is equal if it is stored with the same fields in the same order.
        """
        return self._assign(Assignment("$addToSet", field, value, limits))

    def pull[E](
        self, field: ListField[M, E], value: E, *, limits: Limits | None = None
    ) -> Update[M]:
        """Remove from a list every item equal to `value`, compared as in `add_to_set()`.

        If the list can end up shorter than its `min_length`, `limits` says what to do, as in
        `inc()`.
        """
        return self._assign(Assignment("$pullAll", field, value, limits))

    def pull_where[E](
        self,
        field: ListField[M, E],
        condition: About[E],
        /,
        *others: About[E],
        limits: Literal["ignore"] | None = None,
    ) -> Update[M]:
        """Remove from a list every embedded model that meets all the conditions.

        `pull_where(Order.items, Item.sku.eq("x"))`. In a union, only the values of the variant that
        the conditions are about. If the list has a `min_length`, it needs `limits="ignore"`,
        because MongoDB does not check how many items would be left.
        """
        # The conditions are checked here, as in `matches()`.
        chosen = cast("FieldRef[M, Any]", field).matches(condition, *others)
        return self._assign(Assignment("$pull", cast("FieldRef[M, Any]", field), chosen, limits))

    def unset(self, field: FieldRef[M, Any]) -> Update[M]:
        """Remove the key. Not the same as assigning `None`."""
        return self._assign(Assignment("$unset", field))

    def apply(self, patch: Contract[M]) -> Update[M]:
        """Set only the fields present in the contract."""
        source = type(patch).__odeem_source__
        if source is None or not issubclass(self.model, source):
            raise InvalidContractError(f"Not a contract of {self.model.__name__}")
        result = self
        for name, value in patch.provided().items():
            result = result.set(FieldRef(self.model, (name,)), plain_value(self.model, name, value))
        return result

    def or_insert(self, data: M | Contract[M], /, **internal: Any) -> Upsert[M]:
        """Insert this document if `where()` finds none. An upsert, in MongoDB terms.

        The changes apply in both cases, on top of `data` when inserting. `where()` compares with
        `eq()` the identity, or every field of a declared unique index, which must exist in the
        database. `internal` provides the values that the contract does not expose.
        """
        from .upsert import Upsert

        return Upsert(self, data, internal)

    def compile(self, *, now: datetime) -> UpdateCommand:
        """Command that will be sent. `now` is explicit to make it reproducible."""
        update, kinds, validity = self.changes(now)
        return UpdateCommand(
            collection=self.model.__odeem_collection__,
            filter=_known_filter(
                self.model,
                _filter(self.model, self.predicates, [*kinds, *validity], writes=True),
                self.unknown,
            ),
            update=update,
        )

    def changes(self, now: datetime) -> tuple[Document, list[Document], list[Document]]:
        """Operators of the update, and the conditions they add to the filter.

        The first ones choose the variants of unions. The last ones keep the document valid: it
        may exist and not meet them.
        """
        if not self.assignments:
            raise InvalidQueryError("The update has no changes")
        update: dict[str, Document] = {}
        paths: list[str] = []
        chosen: _Chosen = {}
        limits: list[Document] = []
        inside: list[list[Step]] = []
        for item in self.assignments:
            found = steps(item.field)
            leaf = found[-1]
            path = leaf.field.bson_name
            if len(found) > 1:
                path = ".".join([step.field.bson_name for step in found])
                # Removing creates nothing.
                if item.op != "$unset" and item.op not in REMOVALS:
                    inside.append(self._with_kinds(found))
            self._guard(item, found, path, paths, chosen)
            paths.append(path)
            value: Any = ""
            if item.op in LIST_OPS:
                op = cast("ListOp", item.op)
                rules = rules_of(item.field, leaf)
                if op == "$pull":
                    value = {"$and": _conditions_on_one(item.value)[1]}
                else:
                    accepts = rules.operand if op == "$pullAll" else rules.item
                    value = encode(_check(accepts, item.value, item.field))
                found = self._with_kinds(found)
                if limit := length_condition(
                    item.field, path, found, rules, op, value, item.limits
                ):
                    limits.append(limit)
                if op == "$pullAll":
                    # `$pull` would read a document as a condition.
                    value = [value]
            elif item.op != "$unset":
                # An increment is not the final value: only its type is checked.
                adapter = query_adapter if item.op == "$inc" else write_adapter
                checked = _check(adapter(leaf.owners[0], leaf.field.name), item.value, item.field)
                value = encode(checked)
                if item.op == "$inc":
                    limit = increment_condition(
                        item.field, path, self._with_kinds(found), checked, item.limits
                    )
                    if limit is not None:
                        limits.append(limit)
            elif any(metadata(model)[leaf.field.name].required for model in leaf.owners):
                raise InvalidQueryError(f"{item.field} is required and cannot be removed")
            update.setdefault(item.op, {})[path] = value
        for field in metadata(self.model).fields.values():
            if field.managed == "updated_at":
                update.setdefault("$set", {})[field.bson_name] = utc_ms(now)
            elif field.managed == "revision":
                update.setdefault("$inc", {})[field.bson_name] = 1
        # A field of one variant must not end up inside another.
        chosen_kinds = [{path: variants.condition(m)} for path, (variants, m) in chosen.items()]
        if inside:
            limits += parent_conditions(inside)
        return cast("Document", update), chosen_kinds, limits

    def _with_kinds(self, found: list[Step]) -> list[Step]:
        """An update of the base model also reaches the documents of its subclasses."""
        if self.model.__odeem_root__ is not self.model:
            return found
        first = found[0]
        owners = (*first.owners, *self.model.__odeem_kinds__.values())
        return [Step(owners, first.field), *found[1:]]

    def _guard(
        self, item: Assignment, found: list[Step], path: str, paths: list[str], chosen: _Chosen
    ) -> None:
        variants: Variants | None = None
        last = len(found) - 1
        for position, step in enumerate(found):
            field = step.field
            if variants is not None:
                names = [s.field.bson_name for s in found[:position]]
                self._choose(item, ".".join([*names, variants.bson_name]), variants, step, chosen)
            if field.managed or (step.owners[0] is self.model and field.bson_name == "_id"):
                raise InvalidQueryError(f"{item.field} is managed by Odeem")
            if position < last:
                for owner in step.owners:
                    if reason := _not_inside(owner, field.name):
                        raise InvalidQueryError(f"{item.field}: {reason}")
            if field.method_validators:
                raise InvalidQueryError(
                    f"{item.field}: a partial update does not run @field_validator; "
                    "declare the validator in Annotated"
                )
            owners = step.owners
            if position == 0 and self.model.__odeem_root__ is self.model:
                # An update of the base model also reaches the documents of its subclasses.
                owners = (*owners, *self.model.__odeem_kinds__.values())
            for model in owners:
                if (rules := metadata(model).model_validators) and not self.unchecked:
                    raise InvalidQueryError(
                        f"{item.field}: a partial update cannot check {rules} of "
                        f"{model.__name__}; if this is deliberate, use without_model_validators()"
                    )
            variants = field.variants
        for other in paths:
            if path == other or path.startswith(f"{other}.") or other.startswith(f"{path}."):
                raise ConflictingUpdateError(
                    f"{self.model.__name__}: {other!r} and {path!r} overlap"
                )

    def _choose(
        self, item: Assignment, path: str, variants: Variants, step: Step, chosen: _Chosen
    ) -> None:
        if item.op == "$unset" and step.field.name == variants.discriminator:
            raise InvalidQueryError(f"{item.field} tells the variants apart and cannot be removed")
        models = step.owners
        if path in chosen:
            models = tuple(m for m in chosen[path][1] if m in models)
        if not models:
            raise ConflictingUpdateError(f"{item.field}: the update writes to different variants")
        chosen[path] = (variants, models)

    def _command(self) -> UpdateCommand:
        if not self.predicates:
            raise InvalidQueryError("An update needs where()")
        return self.compile(now=datetime.now(UTC))

    async def one(self, *, using: OdeemContext | None = None) -> UpdateResult:
        """Update at most one document."""
        command = self._command()
        if self.order:
            raise InvalidQueryError("sort() only applies to one_and_return()")
        async with operation(using) as scope:
            await _reject_unknown(scope, self, command.collection, command.filter)
            result = await scope.collection(command.collection).update_one(
                command.filter, command.update, session=scope.session
            )
        return UpdateResult(result.matched_count, result.modified_count)

    async def many(self, *, using: OdeemContext | None = None) -> UpdateResult:
        """Update every document that matches."""
        command = self._command()
        if self.order:
            raise InvalidQueryError("sort() only applies to one_and_return()")
        async with operation(using) as scope:
            await _reject_unknown(scope, self, command.collection, command.filter)
            result = await scope.collection(command.collection).update_many(
                command.filter, command.update, session=scope.session
            )
        return UpdateResult(result.matched_count, result.modified_count)

    async def one_and_return(
        self, returning: Literal["before", "after"], *, using: OdeemContext | None = None
    ) -> M | None:
        """Find and modify in a single atomic command (`find_one_and_update`)."""
        if self.unknown:
            raise InvalidQueryError(
                f"{self.model.__name__}: a document of an unknown kind has no class to be loaded "
                "as; use any_kind() with one() or many()"
            )
        command = self._command()
        async with operation(using) as scope:
            await _reject_unknown(scope, self, command.collection, command.filter)
            document = await scope.collection(command.collection).find_one_and_update(
                command.filter,
                command.update,
                sort=[(resolve(o.field)[1], o.direction) for o in self.order] or None,
                return_document=(
                    ReturnDocument.AFTER if returning == "after" else ReturnDocument.BEFORE
                ),
                session=scope.session,
            )
        return None if document is None else _load(self.model, self.model, document)


@dataclass(frozen=True, slots=True)
class DeleteCommand:
    collection: str
    filter: Document


@dataclass(frozen=True, slots=True)
class Delete[M: Model]:
    """Immutable delete: each method returns a new one. See `Model.delete()`."""

    model: type[M]
    predicates: tuple[Expr[M], ...] = ()
    unknown: bool = False

    def any_kind(self) -> Delete[M]:
        """Let a base model delete documents of a kind that it does not know."""
        _require_base(self.model)
        return replace(self, unknown=True)

    def where(self, *exprs: Expr[M]) -> Delete[M]:
        """Add conditions. All of them must match, and at least one is required."""
        return replace(self, predicates=_add_predicates(self.model, self.predicates, exprs))

    def compile(self) -> DeleteCommand:
        """Command that will be sent. Pure: needs no context or connection."""
        if not self.predicates:
            raise InvalidQueryError("A delete needs where()")
        wanted = _filter(self.model, self.predicates, writes=True)
        return DeleteCommand(
            self.model.__odeem_collection__, _known_filter(self.model, wanted, self.unknown)
        )

    async def one(self, *, using: OdeemContext | None = None) -> int:
        """Delete at most one document and return how many were deleted."""
        command = self.compile()
        async with operation(using) as scope:
            await _reject_unknown(scope, self, command.collection, command.filter)
            result = await scope.collection(command.collection).delete_one(
                command.filter, session=scope.session
            )
        return result.deleted_count

    async def many(self, *, using: OdeemContext | None = None) -> int:
        """Delete every document that matches, and return how many were deleted."""
        command = self.compile()
        async with operation(using) as scope:
            await _reject_unknown(scope, self, command.collection, command.filter)
            result = await scope.collection(command.collection).delete_many(
                command.filter, session=scope.session
            )
        return result.deleted_count


def plain_value(model: type[Embedded], name: str, value: Any) -> Any:
    """Validate a nested contract in lax mode to obtain the embedded model."""
    data = plain(value)
    return write_adapter(model, name).validate_python(data) if data is not value else value
