"""Declared indexes and a read-only comparison with the ones a collection has."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any, Literal, get_args, get_origin

from pymongo import IndexModel
from pymongo.collation import Collation

from .codec import embeds_one, same_bson
from .context import OdeemContext, operation
from .errors import InvalidIndexError, TransactionError
from .fields import Compare, Expr, Logical, Order
from .meta import FieldMeta, is_union, kind_condition, metadata, resolve, unwrap
from .model import Embedded, Model
from .query import compile_expr

type Keys = tuple[tuple[str, int], ...]

_MAX_TTL = 2**31 - 1
_PARTIAL_OPERATORS = {"$eq", "$gt", "$gte", "$lt", "$lte", "$in", "$and", "$or"}
# Collation options the server fills in. Some locales have other defaults.
_COLLATION_DEFAULTS: Mapping[str, Any] = {
    "caseLevel": False,
    "caseFirst": "off",
    "strength": 3,
    "numericOrdering": False,
    "alternate": "non-ignorable",
    "maxVariable": "punct",
    "normalization": False,
    "backwards": False,
}


@dataclass(frozen=True, slots=True, init=False)
class Index:
    """Index declared in `Model.indexes()`. Declaring it does not create it."""

    keys: tuple[Order[Any], ...]
    name: str | None
    unique: bool
    sparse: bool
    where: Expr[Any] | None
    expire_after: timedelta | None
    collation: Collation | None

    def __init__(
        self,
        *keys: Order[Any],
        name: str | None = None,
        unique: bool = False,
        sparse: bool = False,
        where: Expr[Any] | None = None,
        expire_after: timedelta | None = None,
        collation: Collation | None = None,
    ) -> None:
        """`where` makes the index partial; `expire_after` makes it delete old documents."""
        for attribute, value in (
            ("keys", keys),
            ("name", name),
            ("unique", unique),
            ("sparse", sparse),
            ("where", where),
            ("expire_after", expire_after),
            ("collation", collation),
        ):
            object.__setattr__(self, attribute, value)


@dataclass(frozen=True, slots=True)
class IndexSpec:
    """Declared index with its MongoDB names and options."""

    name: str
    keys: Keys
    options: Mapping[str, Any]

    def to_pymongo(self) -> IndexModel:
        """Value that `collection.create_indexes()` accepts."""
        return IndexModel(list(self.keys), name=self.name, **self.options)


type IndexState = Literal["missing", "equivalent", "different", "conflict", "additional"]


@dataclass(frozen=True, slots=True)
class IndexCheck:
    """Comparison of one index. `declared` or `stored` is `None` if that side does not have it."""

    state: IndexState
    declared: IndexSpec | None
    stored: Mapping[str, Any] | None
    """The index as MongoDB describes it."""
    differences: tuple[str, ...] = ()
    """Options with another value."""
    unverified: tuple[str, ...] = ()
    """Stored options that Odeem cannot compare with the declaration."""


@dataclass(frozen=True, slots=True)
class IndexPlan:
    """Result of an inspection. It never changes the collection."""

    collection: str
    checks: tuple[IndexCheck, ...]

    def _in(self, state: IndexState) -> tuple[IndexCheck, ...]:
        return tuple(c for c in self.checks if c.state == state)

    @property
    def missing(self) -> tuple[IndexCheck, ...]:
        """Declared, and not in the collection."""
        return self._in("missing")

    @property
    def equivalent(self) -> tuple[IndexCheck, ...]:
        """Present with the same definition, although the name may be another."""
        return self._in("equivalent")

    @property
    def different(self) -> tuple[IndexCheck, ...]:
        """Present with other options: MongoDB would refuse to create the declared one."""
        return self._in("different")

    @property
    def conflicts(self) -> tuple[IndexCheck, ...]:
        """The name belongs to an index over other keys."""
        return self._in("conflict")

    @property
    def additional(self) -> tuple[IndexCheck, ...]:
        """Present but not declared. Another application may need them."""
        return self._in("additional")

    @property
    def satisfied(self) -> bool:
        """MongoDB lists every declared index with the same definition. Ignores the additional ones.

        It does not mean that they are ready: MongoDB also lists an index that is being built, and
        a unique one may still fail. Nor does it consider `IndexCheck.unverified`.
        """
        return not (self.missing or self.different or self.conflicts)


# --------------------------------------------------------------------------- declaration


def declared_indexes(model: type[Model]) -> tuple[IndexSpec, ...]:
    """Indexes from `UniqueIndex()` and `Model.indexes()`. Performs no IO.

    Models that share a collection also share this result. The indexes that only one kind declares
    are partial: they cover its documents and no others.
    """
    model = model.__odeem_root__ or model
    specs = _specs(model)
    if model.__odeem_root__ is not None:
        inherited = tuple(specs)
        for subclass in model.__odeem_kinds__.values():
            specs += _specs_of_kind(subclass, inherited)
    for position, spec in enumerate(specs):
        if spec.keys == (("_id", 1),):
            raise InvalidIndexError(f"{model.__name__}: MongoDB always has a unique index on _id")
        for other in specs[:position]:
            if spec.name == other.name:
                raise InvalidIndexError(
                    f"{model.__name__}: two indexes are named {spec.name!r}; pass another name"
                )
            if spec.keys == other.keys and same_bson(
                _identity(spec.options), _identity(other.options)
            ):
                raise InvalidIndexError(
                    f"{model.__name__}: {other.name!r} and {spec.name!r} are the same index"
                )
    return tuple(specs)


def _specs(model: type[Model]) -> list[IndexSpec]:
    specs = [
        IndexSpec(f"{path}_1", ((path, 1),), MappingProxyType({"unique": True}))
        for path in _unique_paths(model, model)
    ]
    return specs + [_compile(model, index) for index in model.indexes()]


def _specs_of_kind(model: type[Model], inherited: tuple[IndexSpec, ...]) -> list[IndexSpec]:
    """Indexes that the base model does not declare, limited to the documents of `model`."""
    condition = kind_condition(model)
    found: list[IndexSpec] = []
    for spec in _specs(model):
        if spec in inherited:
            continue
        options = dict(spec.options)
        if "sparse" in options:
            raise InvalidIndexError(
                f"{model.__name__}: {spec.name!r} only covers one kind, which makes it partial, "
                "and MongoDB does not support an index that is also sparse"
            )
        where = options.get("partialFilterExpression")
        options["partialFilterExpression"] = {"$and": [condition, where]} if where else condition
        generated = "_".join(f"{path}_{direction}" for path, direction in spec.keys)
        name = f"{generated}_{model.__odeem_kind__}" if spec.name == generated else spec.name
        found.append(IndexSpec(name, spec.keys, MappingProxyType(options)))
    return found


def _unique_paths(
    root: type[Model], model: type[Embedded], prefix: str = "", seen: tuple[Any, ...] = ()
) -> Iterator[str]:
    for field in metadata(model).fields.values():
        path = prefix + field.bson_name
        if field.unique:
            if model in seen:
                raise InvalidIndexError(f"{root.__name__}: UniqueIndex() in a recursive model")
            yield path
        if model in seen:
            continue
        for inner in field.embedded_models if field.variants else ():
            for nested in _unique_paths(root, inner, f"{path}.", (*seen, model)):
                # The documents of the other variants would all count as null.
                raise InvalidIndexError(
                    f"{root.__name__}: {nested!r} is inside a union, where UniqueIndex() is not "
                    "supported; declare a partial index in indexes()"
                )
        if field.embedded is None:
            continue
        for nested in _unique_paths(root, field.embedded, f"{path}.", (*seen, model)):
            if not embeds_one(field) and not _is_list(field):
                raise InvalidIndexError(
                    f"{root.__name__}: {path!r} has dynamic keys, so {nested!r} cannot be indexed"
                )
            yield nested


def _is_list(field: FieldMeta) -> bool:
    options = get_args(field.annotation) if is_union(field.annotation) else (field.annotation,)
    return all(
        get_origin(unwrap(o)[0]) in (list, set, frozenset, tuple)
        for o in options
        if o is not type(None)
    )


def _compile(model: type[Model], index: Index) -> IndexSpec:
    where = model.__name__
    keys: list[tuple[str, int]] = []
    if not index.keys:
        raise InvalidIndexError(f"{where}: an index needs at least one key")
    for order in index.keys:
        if not isinstance(order, Order):
            raise InvalidIndexError(f"{where}: index keys are written as field.asc() or .desc()")
        if not issubclass(model, order.model):
            raise InvalidIndexError(f"{order.field} does not belong to {where}")
        path = resolve(order.field)[1]
        if path in dict(keys):
            raise InvalidIndexError(f"{where}: {path!r} is repeated in an index")
        keys.append((path, order.direction))

    options: dict[str, Any] = {}
    if index.unique:
        options["unique"] = True
    if index.sparse:
        options["sparse"] = True
    if index.where is not None:
        if index.sparse:
            raise InvalidIndexError(f"{where}: an index cannot be both sparse and partial")
        if not isinstance(index.where, Expr):
            raise InvalidIndexError(f"{where}: `where` only accepts an Odeem expression")
        _check_partial(model, index.where)
        options["partialFilterExpression"] = compile_expr(index.where)
    if index.expire_after is not None:
        options["expireAfterSeconds"] = _ttl(model, index)
    if index.collation is not None:
        options["collation"] = index.collation.document
    name = index.name or "_".join(f"{path}_{direction}" for path, direction in keys)
    return IndexSpec(name, tuple(keys), MappingProxyType(options))


def _check_partial(model: type[Model], expr: Expr[Any]) -> None:
    if not issubclass(model, expr.model):
        raise InvalidIndexError(f"The partial filter does not belong to {model.__name__}")
    if isinstance(expr, (Compare, Logical)) and expr.op not in _PARTIAL_OPERATORS:
        raise InvalidIndexError(
            f"{model.__name__}: MongoDB does not support {expr.op} in a partial index"
        )
    if isinstance(expr, Logical):
        for item in expr.items:
            _check_partial(model, item)


def _ttl(model: type[Model], index: Index) -> int:
    assert index.expire_after is not None
    seconds = index.expire_after.total_seconds()
    if len(index.keys) != 1:
        raise InvalidIndexError(f"{model.__name__}: an index that expires has a single key")
    if seconds != int(seconds) or not 0 <= seconds <= _MAX_TTL:
        raise InvalidIndexError(
            f"{model.__name__}: `expire_after` must be whole seconds, up to {_MAX_TTL}"
        )
    leaf, path = resolve(index.keys[0].field)
    if not _holds_datetime(leaf.annotation):
        # MongoDB would accept the index and never delete anything.
        raise InvalidIndexError(f"{model.__name__}: {path!r} is not a datetime, it never expires")
    return int(seconds)


def _holds_datetime(tp: Any) -> bool:
    base, _ = unwrap(tp)
    if is_union(base) or get_origin(base) is list:
        return any(_holds_datetime(a) for a in get_args(base))
    return base is datetime


# --------------------------------------------------------------------------- inspection


def _identity(options: Mapping[str, Any]) -> dict[str, Any]:
    """Options that let MongoDB hold two indexes over the same keys."""
    names = ("unique", "sparse", "partialFilterExpression", "collation")
    return {name: options[name] for name in names if options.get(name)}


def _compare(
    options: Mapping[str, Any], stored: Mapping[str, Any]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Names of the options that differ, and of those that cannot be compared."""
    different: list[str] = []
    unverified: list[str] = []
    for name in ("unique", "sparse", "hidden"):
        if bool(options.get(name)) != bool(stored.get(name)):
            different.append(name)
    if options.get("expireAfterSeconds") != stored.get("expireAfterSeconds"):
        different.append("expireAfterSeconds")
    name = "partialFilterExpression"
    if not same_bson(options.get(name), stored.get(name)):
        different.append(name)

    wanted, found = options.get("collation"), stored.get("collation")
    if (wanted is None) != (found is None):
        different.append("collation")
    elif wanted is not None and found is not None:
        for key, value in found.items():
            if key in wanted:
                if wanted[key] != value:
                    different.append(f"collation.{key}")
            elif key != "version" and _COLLATION_DEFAULTS.get(key) != value:
                unverified.append(f"collation.{key}")

    known = {"v", "key", "name", "ns", "background", "unique", "sparse", "hidden"}
    known |= {"expireAfterSeconds", "partialFilterExpression", "collation"}
    unverified += [key for key in stored if key not in known]
    return tuple(different), tuple(unverified)


def _keys(stored: Mapping[str, Any]) -> tuple[tuple[str, Any], ...]:
    return tuple(stored["key"].items())


def _check(
    spec: IndexSpec, existing: list[dict[str, Any]], inherited: Mapping[str, Any] | None
) -> IndexCheck:
    options = dict(spec.options)
    if "collation" not in options and inherited:
        options["collation"] = inherited
    same_keys = [
        (stored, *_compare(options, stored)) for stored in existing if _keys(stored) == spec.keys
    ]
    for stored, differences, unverified in same_keys:
        if not differences:
            return IndexCheck("equivalent", spec, stored, (), unverified)
    for stored, differences, unverified in same_keys:
        # With another name it is a separate index, unless MongoDB tells them apart by neither.
        if stored["name"] == spec.name or set(differences) <= {"expireAfterSeconds", "hidden"}:
            return IndexCheck("different", spec, stored, differences, unverified)
    for stored in existing:
        if stored["name"] == spec.name:
            return IndexCheck("conflict", spec, stored, ("key",))
    return IndexCheck("missing", spec, None)


async def inspect_indexes(model: type[Model], using: OdeemContext | None) -> IndexPlan:
    declared = declared_indexes(model)
    name = model.__odeem_collection__
    async with operation(using) as scope:
        if scope.session is not None:
            raise TransactionError("MongoDB cannot list indexes inside a transaction")
        collection = scope.collection(name)
        # An index without its own collation takes the one of the collection.
        inherited = (await collection.options()).get("collation")
        async with await collection.list_indexes() as cursor:
            existing = [dict(index) async for index in cursor]
    checks = [_check(spec, existing, inherited) for spec in declared]
    used = {c.stored["name"] for c in checks if c.stored is not None}
    checks += [
        IndexCheck("additional", None, stored)
        for stored in existing
        if stored["name"] not in used and stored["name"] != "_id_"
    ]
    return IndexPlan(name, tuple(checks))
