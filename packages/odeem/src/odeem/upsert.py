"""Upserts: change the document that a unique key identifies, or insert it if there is none."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import localcontext
from functools import cache
from typing import Any, Literal, get_origin, overload

from bson import Decimal128, Int64
from bson.decimal128 import create_decimal128_context
from pydantic import ValidationError
from pymongo import ReturnDocument, UpdateOne
from pymongo.errors import BulkWriteError, DuplicateKeyError, WriteConcernError

from .codec import embeds_one, same_bson, utc_ms
from .context import OdeemContext, Scope, operation
from .contracts import Contract
from .errors import InvalidQueryError, InvalidValueError, OdeemError
from .fields import Compare, Expr, Logical
from .indexes import declared_indexes
from .lists import LIST_OPS, REMOVALS, rules_of
from .meta import (
    RESERVED_NAME,
    Step,
    exactly,
    is_union,
    kind_condition,
    known_kinds,
    metadata,
    options,
    steps,
    unwrap,
    write_adapter,
)
from .model import Embedded, Model
from .query import (
    Assignment,
    Update,
    _check,
    _document,
    _load,
    compile_expr,
    partial_write,
    write_concern_error,
    write_errors,
)
from .state import restore

type Document = dict[str, Any]
type Key = tuple[frozenset[str], str | int | None]
"""Paths of a unique index, and the kind it is limited to, if any."""

_ABSENT = object()
_INT64 = range(-(2**63), 2**63)


@dataclass(frozen=True, slots=True)
class UpsertResult:
    """What an upsert did: `inserted`, or else whether it `modified` the document it found."""

    inserted: bool
    modified: bool


@dataclass(frozen=True, slots=True)
class UpsertManyResult:
    """What `upsert_many()` did."""

    inserted: tuple[int, ...]
    """Positions of the upserts that inserted their document."""
    matched: int
    """How many found it."""
    modified: int
    """How many of those changed it."""


@dataclass(frozen=True, slots=True)
class UpsertCommand:
    """Command that is sent with `upsert=True`."""

    collection: str
    filter: Document
    update: Document | list[Document]
    """Operators, or a pipeline if a counter does not start from 0."""


@dataclass(frozen=True, slots=True)
class Upsert[M: Model]:
    """An update with the document to insert if there is none. See `Update.or_insert()`."""

    update: Update[M]
    data: M | Contract[M]
    internal: Mapping[str, Any]

    def compile(self, *, now: datetime) -> UpsertCommand:
        """Command that will be sent. Needs no context.

        A generated identity is different in every call.
        """
        return self._compile(now)[0]

    def _compile(self, now: datetime) -> tuple[UpsertCommand, Document, list[Key]]:
        """The command, what `where()` compares, and the unique keys among it."""
        update, model = self.update, self.update.model
        if update.order:
            raise InvalidQueryError("sort() cannot be combined with or_insert()")
        if update.unknown:
            raise InvalidQueryError("any_kind() cannot be combined with or_insert()")
        where = _equalities(model, update.predicates)
        keys = [key for key in _unique_keys(model) if key[0] <= where.keys()]
        if not keys:
            raise InvalidQueryError(
                f"{model.__name__}: an upsert needs where() to compare the identity, or every "
                "field of a unique index that the model declares; without one, simultaneous "
                "upserts would insert the document several times"
            )
        document = _document(model, self.data, self.internal, utc_ms(now))
        for path, value in where.items():
            if value is None or not same_bson(value, _at(document, path)):
                raise InvalidQueryError(
                    f"{model.__name__}: {path!r} must have the same value, other than null, in "
                    "where() and in the document to insert"
                )
        # Without changes, a document that exists stays as it is: dates and revision included.
        operators, conditions = self._changes(now)
        filter_: Document = {path: {"$eq": value} for path, value in where.items()}
        for path, condition in _conditions(model, conditions):
            allowed = condition["$in"] if "$in" in condition else [condition["$eq"]]
            if (value := _at(document, path)) not in allowed:
                raise InvalidQueryError(
                    f"{model.__name__}: the document to insert has another variant in {path!r}"
                )
            # MongoDB does not accept two equalities for one path in an upsert.
            filter_[path] = exactly({"$eq": value}) if path in where else condition
        if self._fits(where, document, operators):
            sent: Document | list[Document] = _operators(document, operators)
        else:
            if "_id" in where:
                filter_[RESERVED_NAME] = {"$eq": None}
            sent = _pipeline(model, filter_, document, operators)
        return UpsertCommand(model.__odeem_collection__, filter_, sent), where, keys

    def _changes(self, now: datetime) -> tuple[Document, list[Document]]:
        """Operators, and conditions on the variants that they write to.

        A document that exists and does not meet another condition would not be found, and MongoDB
        would try to insert it: whatever needs one is rejected.
        """
        update = self.update
        if not update.assignments:
            return {}, []
        for item in update.assignments:
            if item.limits == "check":
                raise InvalidQueryError(
                    f'{item.field}: an upsert cannot use limits="check"; insert the document '
                    "first, without changes, and then use update()"
                )
        operators, kinds, validity = update.changes(now)
        for condition in validity:
            path = next(iter(condition))
            raise InvalidQueryError(
                f"{update.model.__name__}: {path!r} may be missing in a document that exists, and "
                "a change inside would leave it incomplete; in an upsert, assign it whole"
            )
        return operators, kinds

    def _fits(self, where: Document, document: Document, operators: Document) -> bool:
        """Check the document to insert with the changes on top of it.

        Returns whether the operators of MongoDB, which start from nothing, would give the same.
        """
        update, model = self.update, self.update.model
        same = True
        final = document
        for item in update.assignments:
            found = steps(item.field)
            path = ".".join([step.field.bson_name for step in found])
            for other in where:
                if _overlap(path, other):
                    raise InvalidQueryError(
                        f"{model.__name__}: {path!r} identifies the document in where(), so an "
                        "upsert cannot change it"
                    )
            if item.op == "$unset":
                if update.unchecked:
                    final = _with(final, path, _ABSENT)
                continue
            parent = path.rpartition(".")[0] if len(found) > 1 else ""
            if parent and not isinstance(_at(document, parent), dict):
                raise InvalidQueryError(
                    f"{model.__name__}: the document to insert has no {parent!r}, and a change "
                    "inside would leave it incomplete"
                )
            value = operators[item.op][path]
            if item.op in LIST_OPS:
                value = self._new_list(item, found[-1], _at(document, path), value)
            if item.op == "$inc" and (start := _at(document, path)) is not _ABSENT:
                if start is None:
                    raise InvalidQueryError(
                        f"{model.__name__}: {path!r} is null in the document to insert, and inc() "
                        "needs a number"
                    )
                total = _add(start, value)
                if isinstance(total, int) and total not in _INT64:
                    raise InvalidValueError(f"{item.field}: the sum does not fit in 64 bits")
                same = same and same_bson(total, value)
                value = total
            if item.op == "$inc":
                leaf = found[-1]
                plain = value.to_decimal() if isinstance(value, Decimal128) else value
                _check(write_adapter(leaf.owners[0], leaf.field.name), plain, item.field)
            if update.unchecked:
                final = _with(final, path, value)
        if update.unchecked:
            # The update skipped the model validators, but here the whole document is known.
            try:
                _load(model, model, final)
            except ValidationError as error:
                kinds = ", ".join(sorted({e["type"] for e in error.errors(include_input=False)}))
                raise InvalidValueError(
                    f"{model.__name__}: the changes make the document to insert invalid ({kinds})"
                ) from None
        if not same and any(item.op in LIST_OPS for item in update.assignments):
            raise InvalidQueryError(
                f"{model.__name__}: an upsert cannot change a list together with an inc() that "
                "does not start from 0 in the document to insert; insert it first, without "
                "changes, and then use update()"
            )
        return same

    def _new_list(self, item: Assignment, leaf: Step, start: Any, value: Any) -> list[Any]:
        """The list of a new document. MongoDB starts from nothing, whatever the document has."""
        if item.op in REMOVALS:
            raise InvalidQueryError(
                f"{item.field}: an upsert cannot remove items from a list; use update()"
            )
        if start is not _ABSENT and start != []:
            raise InvalidQueryError(
                f"{item.field}: an upsert only adds to a list that is empty in the document to "
                "insert"
            )
        owner, name = leaf.owners[0], leaf.field.name
        whole = rules_of(item.field, leaf).container([item.value])
        _check(write_adapter(owner, name), whole, item.field)
        return [value]

    async def one(self, *, using: OdeemContext | None = None) -> UpsertResult:
        """Change the document, or insert it."""
        command = self.compile(now=datetime.now(UTC))
        async with operation(using) as scope:
            collection = scope.collection(command.collection)
            result = await _again_if_beaten(
                scope,
                lambda: collection.update_one(
                    command.filter, command.update, upsert=True, session=scope.session
                ),
            )
        return UpsertResult(result.upserted_id is not None, bool(result.modified_count))

    @overload
    async def one_and_return(
        self, returning: Literal["after"], *, using: OdeemContext | None = None
    ) -> M: ...
    @overload
    async def one_and_return(
        self, returning: Literal["before"], *, using: OdeemContext | None = None
    ) -> M | None: ...
    async def one_and_return(
        self, returning: Literal["before", "after"], *, using: OdeemContext | None = None
    ) -> M | None:
        """Like `one()`, in a single atomic command that also returns the entity.

        `"before"` returns `None` if the document was inserted.
        """
        command = self.compile(now=datetime.now(UTC))
        model = self.update.model
        order = ReturnDocument.AFTER if returning == "after" else ReturnDocument.BEFORE
        async with operation(using) as scope:
            collection = scope.collection(command.collection)
            document = await _again_if_beaten(
                scope,
                lambda: collection.find_one_and_update(
                    command.filter,
                    command.update,
                    upsert=True,
                    return_document=order,
                    session=scope.session,
                ),
            )
            if document is None:
                return None
            try:
                entity = _load(model, model, document)
            except (ValidationError, OdeemError) as error:
                error.add_note(
                    "The upsert was applied, and the document cannot be read: do not repeat it."
                )
                raise
            scope.on_abort(lambda: restore(entity, None))
        return entity


async def _again_if_beaten(scope: Scope, send: Callable[[], Any]) -> Any:
    """Send, and once more if another process inserted the document in between.

    The server does it too, but only if `where()` has the fields of the index and no others. The
    index in the error does not tell the cases apart: MongoDB names one, and there may be several.
    """
    try:
        return await send()
    except DuplicateKeyError:
        if scope.session is not None:
            raise  # The transaction is already aborted.
    return await send()


async def upsert_many[M: Model](
    model: type[M], upserts: Iterable[Upsert[M]], using: OdeemContext | None
) -> UpsertManyResult:
    now = datetime.now(UTC)
    items: list[Upsert[M]] = []
    writes: list[UpdateOne] = []
    seen: dict[Key, set[Any]] | None = None
    for index, item in enumerate(upserts):
        if (
            not isinstance(item, Upsert)
            or not issubclass(item.update.model, model)
            or item.update.model.__odeem_collection__ != model.__odeem_collection__
        ):
            raise InvalidQueryError(f"upsert_many(): not an or_insert() of {model.__name__}")
        try:
            command, where, keys = item._compile(now)
        except (ValidationError, OdeemError) as error:
            error.add_note(f"In upsert {index} of upsert_many(). Nothing was written.")
            raise
        if seen is None:
            seen = {key: set() for key in keys}
        # Only what all of them compare can tell that two are not for the same document.
        seen = {key: values for key, values in seen.items() if key in keys}
        if not seen:
            raise InvalidQueryError(
                f"{model.__name__}: upsert {index} of upsert_many() does not use the same unique "
                "key as the previous ones"
            )
        for key, values in seen.items():
            identity = tuple(_comparable(where[path]) for path in key[0])
            if identity in values:
                raise InvalidQueryError(
                    f"{model.__name__}: upsert {index} of upsert_many() is for the same document "
                    "as a previous one"
                )
            values.add(identity)
        items.append(item)
        writes.append(UpdateOne(command.filter, command.update, upsert=True))

    inserted: list[int] = []
    matched = modified = 0
    failed: dict[int, Exception] = {}
    unconfirmed: WriteConcernError | None = None
    async with operation(using) as scope:
        collection = scope.collection(model.__odeem_collection__)
        pending = list(range(len(writes)))
        for again in (scope.session is None, False):
            if not pending:
                break
            errors: dict[int, Exception] = {}
            try:
                result = await collection.bulk_write(
                    [writes[i] for i in pending], ordered=False, session=scope.session
                )
                details: Mapping[str, Any] = result.bulk_api_result
            except BulkWriteError as error:
                details = error.details
                errors = write_errors({pending[e["index"]]: e for e in details["writeErrors"]})
                unconfirmed = write_concern_error(details) or unconfirmed
                if not errors and unconfirmed is None:
                    raise
            inserted += [pending[e["index"]] for e in details["upserted"]]
            matched += details["nMatched"]
            modified += details["nModified"]
            # As in `_again_if_beaten()`.
            pending = [i for i, e in errors.items() if again and isinstance(e, DuplicateKeyError)]
            failed |= {i: e for i, e in errors.items() if i not in pending}
        aborted = failed and scope.session is not None
    if failed:
        failed = dict(sorted(failed.items()))
        written = [] if aborted else [item for i, item in enumerate(items) if i not in failed]
        rejected = partial_write(model, len(items), written, failed, unconfirmed)
        raise rejected from unconfirmed
    if unconfirmed is not None:
        raise unconfirmed
    return UpsertManyResult(tuple(sorted(inserted)), matched, modified)


# --------------------------------------------------------------------------- where()


def _equalities(model: type[Model], predicates: Sequence[Expr[Any]]) -> Document:
    """Value of every path that `where()` compares."""
    if not predicates:
        raise InvalidQueryError("An update needs where()")
    found: Document = {}
    for expr in _comparisons(model, predicates):
        ((path, condition),) = compile_expr(expr).items()
        value = condition["$eq"]
        if path in found:
            if not same_bson(found[path], value):
                raise InvalidQueryError(
                    f"{model.__name__}: where() compares {path!r} with two different values"
                )
        elif any(_overlap(path, other) for other in found):
            raise InvalidQueryError(
                f"{model.__name__}: where() of an upsert compares {path!r} twice, whole and inside"
            )
        found[path] = value
    return found


def _comparisons(model: type[Model], exprs: Iterable[Expr[Any]]) -> Iterator[Compare[Any]]:
    for expr in exprs:
        if isinstance(expr, Logical) and expr.op == "$and":
            yield from _comparisons(model, expr.items)
        elif isinstance(expr, Compare) and expr.op == "$eq":
            yield expr
        else:
            raise InvalidQueryError(
                f"{model.__name__}: where() of an upsert only accepts eq(), joined with and"
            )


def _conditions(
    model: type[Model], conditions: Iterable[Document]
) -> Iterator[tuple[str, dict[str, Any]]]:
    """What Odeem adds: a document of another type is not changed, and its key is a duplicate."""
    for condition in conditions:
        yield from condition.items()
    if (known := known_kinds(model)) is not None:
        yield known[0], exactly({"$in": known[1]})
    for path, condition in (kind_condition(model) or {}).items():
        yield path, exactly(condition)


@cache
def _unique_keys(model: type[Model]) -> tuple[Key, ...]:
    """Sets of paths whose values no two documents of the model can share."""
    found: list[Key] = [(frozenset({"_id"}), None)]
    # The unique indexes of a model that shares its collection only cover its own documents.
    own = kind_condition(model)
    for spec in declared_indexes(model):
        partial = spec.options.get("partialFilterExpression")
        if (
            spec.options.get("unique")
            and partial in (None, own)
            and not {"sparse", "collation"} & spec.options.keys()
            and all(_holds_one(model, path) for path, _ in spec.keys)
        ):
            paths = frozenset(path for path, _ in spec.keys)
            found.append((paths, model.__odeem_kind__ if partial else None))
    return tuple(found)


def _holds_one(model: type[Embedded], path: str) -> bool:
    """Whether the path has one value per document, and not those of a list."""
    name, _, rest = path.partition(".")
    field = metadata(model).by_bson.get(name)
    if field is None:
        return False
    if rest:
        return embeds_one(field) and all(_holds_one(m, rest) for m in field.embedded_models)
    base = field.annotation
    for option in options(base) if is_union(base) else [base]:
        kind = unwrap(option)[0]
        kind = get_origin(kind) or kind
        if isinstance(kind, type) and issubclass(kind, (Sequence, Set)):
            return issubclass(kind, (str, bytes))
    return True


def _comparable(value: Any) -> Any:
    """Equal for the values that a unique index takes as equal: `1` and `1.0`, but not `true`."""
    if isinstance(value, Decimal128):
        value = value.to_decimal()
    if isinstance(value, dict):
        return dict, tuple((name, _comparable(v)) for name, v in value.items())
    if isinstance(value, list):
        return list, tuple(_comparable(v) for v in value)
    if value != value:
        return "NaN"
    return isinstance(value, bool), value


# --------------------------------------------------------------------------- changes


def _overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(f"{right}.") or right.startswith(f"{left}.")


def _at(document: Any, path: str) -> Any:
    for name in path.split("."):
        if not isinstance(document, dict) or name not in document:
            return _ABSENT
        document = document[name]
    return document


def _with(document: Document, path: str, value: Any) -> Document:
    """Copy of the document with another value, or without it."""
    name, _, rest = path.partition(".")
    if rest:
        inner = document.get(name)
        if not isinstance(inner, dict):
            return document  # Only for a removal: there is nothing to remove.
        value = _with(inner, rest, value)
    if value is _ABSENT:
        return {k: v for k, v in document.items() if k != name}
    return {**document, name: value}


def _add(left: Any, right: Any) -> Any:
    """The sum, with the type that MongoDB would give it."""
    if isinstance(left, Decimal128) or isinstance(right, Decimal128):
        pair = [v.to_decimal() if isinstance(v, Decimal128) else v for v in (left, right)]
        with localcontext(create_decimal128_context()) as context:
            return Decimal128(context.add(*pair))
    total = left + right
    if isinstance(total, int) and Int64 in (type(left), type(right)) and total in _INT64:
        return Int64(total)
    return total


def _operators(document: Document, operators: Document) -> Document:
    written = {path for paths in operators.values() for path in paths}
    parents = {path[:i] for path in written if "." in path for i, c in enumerate(path) if c == "."}
    if parents:
        rest = dict(_untouched(document, written, parents))
    else:
        rest = {name: value for name, value in document.items() if name not in written}
    return {**operators, "$setOnInsert": rest}


def _untouched(
    document: Document, written: set[str], parents: set[str], prefix: str = ""
) -> Iterator[tuple[str, Any]]:
    """Largest parts of the document that no other operator writes."""
    for name, value in document.items():
        path = prefix + name
        if path in parents and isinstance(value, dict):
            yield from _untouched(value, written, parents, f"{path}.")
        elif path not in written:
            yield path, value


def _pipeline(
    model: type[Model], filter_: Document, document: Document, operators: Document
) -> list[Document]:
    """The same as the operators, starting from the document to insert when there is none.

    Values travel inside `$literal`, so that none is read as an expression.
    """
    if RESERVED_NAME in filter_:
        # Only an insertion writes that null, next to what the filter compares and nothing else.
        names = {"$map": {"input": {"$objectToArray": "$$ROOT"}, "in": "$$this.k"}}
        known = sorted({path.partition(".")[0] for path in filter_})
        is_new: Document = {
            "$and": [
                {"$eq": [{"$type": f"${RESERVED_NAME}"}, "null"]},
                {"$setIsSubset": [names, {"$literal": known}]},
            ]
        }
    else:
        is_new = {"$eq": [{"$type": "$_id"}, "missing"]}
    revision = next(
        (f.bson_name for f in metadata(model).fields.values() if f.managed == "revision"), None
    )
    if revision is not None:
        document = {**document, revision: 0}  # The change adds 1, as to any other.
    values: Document = {p: {"$literal": v} for p, v in operators.get("$set", {}).items()}
    for path, value in operators["$inc"].items():
        values[path] = {"$add": [{"$ifNull": [f"${path}", 0]}, {"$literal": value}]}
    branches = [
        {"case": is_new, "then": {"$literal": document}},
        {"case": {"$and": list(_guards(operators))}, "then": "$$ROOT"},
    ]
    # An expression has no way to fail with a message. This one does not depend on the document,
    # but MongoDB would evaluate a constant even if no document needs it.
    paths = ", ".join(repr(path) for paths in operators.values() for path in paths)
    message = f"{model.__name__}: the stored document does not admit the changes to {paths}"
    nothing = {"$substrCP": [{"$type": "$_id"}, 0, 0]}
    fail = {"$toInt": {"$concat": [{"$literal": message}, nothing]}}
    stages: list[Document] = [
        {"$replaceWith": {"$switch": {"branches": branches, "default": fail}}},
        {"$set": values},
    ]
    if removed := operators.get("$unset"):
        stages.append({"$unset": list(removed)})
    return stages


def _guards(operators: Document) -> Iterator[Document]:
    """What the operators of MongoDB reject and an expression would accept, changing the rest."""
    parents: dict[str, set[str]] = {}
    for op, paths in operators.items():
        for path in paths:
            for i, c in enumerate(path):
                if c == ".":
                    parents.setdefault(path[:i], set()).add(op)
    for path, ops in parents.items():
        kind = {"$type": f"${path}"}
        if ops == {"$unset"}:
            yield {"$ne": [kind, "array"]}
        else:
            yield {"$in": [kind, ["object", "missing"]]}
    for path, value in operators["$inc"].items():
        stored = f"${path}"
        fits: Document = {"$isNumber": stored}
        if isinstance(value, int):
            # Where `$inc` overflows, `$add` turns an integer into a float.
            integer = {"$in": [{"$type": stored}, ["int", "long"]]}
            total = {"$type": {"$add": [stored, {"$literal": value}]}}
            fits = {"$and": [fits, {"$or": [{"$not": [integer]}, {"$ne": [total, "double"]}]}]}
        yield {"$or": [{"$eq": [{"$type": stored}, "missing"]}, fits]}
