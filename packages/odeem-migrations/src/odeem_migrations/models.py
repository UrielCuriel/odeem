"""A description of the models that can be kept in a file and compared with a later one."""

from __future__ import annotations

from collections.abc import Iterable
from enum import Enum
from functools import lru_cache
from importlib import import_module
from typing import Any, get_args, get_origin

from odeem import Embedded, Model, Ref, declared_indexes, metadata
from odeem.codec import embeds_one
from odeem.meta import embedded_in, is_union, unwrap

from .errors import InvalidMigrationError

FORMAT = 1


def import_models(modules: Iterable[str]) -> tuple[type[Model], ...]:
    """Return the models that the modules define or import."""
    found: dict[type[Model], None] = {}
    for name in modules:
        for value in vars(import_module(name)).values():
            if isinstance(value, type) and issubclass(value, Model) and value is not Model:
                found[value] = None
    if not found:
        raise InvalidMigrationError("There are no models in the modules given")
    return tuple(found)


def by_collection(models: Iterable[type[Model]]) -> dict[str, list[type[Model]]]:
    """Group the models that have documents by where those are.

    Of the models that share a collection with `Kind()`, any of them brings all: one that is
    missing would make its documents look wrong.
    """
    found: dict[str, dict[type[Model], None]] = {}
    for model in models:
        root = model.__odeem_root__
        concrete = [model] if root is None else metadata(root).kinds.values()
        found.setdefault(model.__odeem_collection__, {}).update(dict.fromkeys(concrete))
    return {name: list(group) for name, group in found.items()}


def without_kinds(models: Iterable[type[Model]]) -> tuple[type[Model], ...]:
    """Put the base in the place of the models that share its collection and its indexes."""
    return tuple(dict.fromkeys(model.__odeem_root__ or model for model in models))


@lru_cache
def field_names(model: type[Embedded]) -> frozenset[int | str]:
    """Every field name in a model and in those it embeds."""
    found: set[int | str] = set()
    waiting, seen = [model], {model}
    while waiting:
        for name, field in metadata(waiting.pop()).fields.items():
            found.add(name)
            waiting += [inner for inner in field.embedded_models if inner not in seen]
            seen.update(field.embedded_models)
    return frozenset(found)


def describe(models: Iterable[type[Model]]) -> dict[str, Any]:
    """Describe the stored form of the models. The result can be written as JSON.

    Each field has the kinds of document that hold it, and those that require it. In a collection
    without `Kind()` the only kind is `None`, and several models count as one that requires only
    what all of them do.
    """
    collections: dict[str, Any] = {}
    for name, group in sorted(by_collection(models).items()):
        found: dict[Any, list[dict[str, dict[str, Any]]]] = {}
        for model in group:
            found.setdefault(model.__odeem_kind__, []).append(_fields(model))
        kinds = sorted(found, key=repr)
        merged: dict[str, Any] = {}
        for path in sorted({p for each in found.values() for fields in each for p in fields}):
            holds = {k: [fields.get(path) for fields in found[k]] for k in kinds}
            merged[path] = {
                "type": _join(f["type"] for each in holds.values() for f in each if f),
                "in": [k for k in kinds if any(holds[k])],
                "required": [k for k in kinds if all(f and f["required"] for f in holds[k])],
            }
        indexes = {spec.name: spec for model in group for spec in declared_indexes(model)}
        kind_field = metadata(group[0]).kind_field if group else None
        revisions = {_revision(model) for model in group}
        collections[name] = {
            "kind": kind_field.bson_name if kind_field else None,
            "kinds": kinds,
            # Only if every document has it: raising it would add it to the others.
            "revision": revisions.pop() if len(revisions) == 1 else None,
            "fields": merged,
            "indexes": {
                index: {"keys": [list(key) for key in spec.keys], "options": repr(spec.options)}
                for index, spec in sorted(indexes.items())
            },
        }
    return {"format": FORMAT, "collections": collections}


def _revision(model: type[Model]) -> str | None:
    fields = metadata(model).fields.values()
    return next((f.bson_name for f in fields if f.managed == "revision"), None)


def _fields(
    model: type[Embedded], prefix: str = "", seen: tuple[type[Embedded], ...] = ()
) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for field in metadata(model).fields.values():
        path = prefix + field.bson_name
        if path == "_id":
            continue
        kind = field.managed == "kind"
        found[path] = {
            "type": "kind" if kind else _type(field.annotation),
            "required": kind or not field.has_default,
        }
        # Below a list, or a union, a path does not tell which document it is in.
        inner = f"{path}." if field.embedded is not None and embeds_one(field) else f"{path}.*."
        for embedded in field.embedded_models:
            if embedded in (*seen, model):
                continue
            for nested, value in _fields(embedded, inner, (*seen, model)).items():
                other = found.get(nested, value)
                found[nested] = {
                    "type": _join([other["type"], value["type"]]),
                    "required": other["required"] or value["required"],
                }
    return found


def _join(types: Iterable[str]) -> str:
    return " | ".join(sorted({part for name in types for part in name.split(" | ")}))


def _type(tp: Any) -> str:
    """Name a type by what it stores, so that renaming a class is not a change."""
    base, _ = unwrap(tp)
    if get_origin(base) is Ref:
        return "ref"
    if is_union(base):
        return " | ".join(sorted({_type(arg) for arg in get_args(base)}))
    if isinstance(base, type) and get_origin(base) is None:
        if embedded_in(base) is not None:
            return "object"
        if issubclass(base, Enum):
            return f"enum({', '.join(sorted(repr(member.value) for member in base))})"
        return "None" if base is type(None) else base.__name__
    if (origin := get_origin(base)) is not None:
        arguments = ", ".join(
            _type(a) if not isinstance(a, str) else repr(a) for a in get_args(base)
        )
        return f"{getattr(origin, '__name__', str(origin))}[{arguments}]"
    return repr(base) if isinstance(base, (str, int)) else str(base)
