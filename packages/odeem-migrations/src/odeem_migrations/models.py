"""A description of the models that can be kept in a file and compared with a later one."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from enum import Enum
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
    found: dict[str, list[type[Model]]] = {}
    for model in models:
        found.setdefault(model.__odeem_collection__, []).append(model)
    return found


def describe(models: Iterable[type[Model]]) -> dict[str, Any]:
    """Describe the stored form of the models. The result can be written as JSON.

    When several models share a collection, a field is required only if all of them require it.
    """
    collections: dict[str, Any] = {}
    for name, group in sorted(by_collection(models).items()):
        fields = [dict(_fields(model)) for model in group]
        merged: dict[str, Any] = {}
        for path in sorted({path for found in fields for path in found}):
            present = [found[path] for found in fields if path in found]
            merged[path] = {
                "type": " | ".join(sorted({field["type"] for field in present})),
                "required": len(present) == len(group) and all(f["required"] for f in present),
            }
        indexes = {spec.name: spec for model in group for spec in declared_indexes(model)}
        collections[name] = {
            "fields": merged,
            "indexes": {
                index: {"keys": [list(key) for key in spec.keys], "options": repr(spec.options)}
                for index, spec in sorted(indexes.items())
            },
        }
    return {"format": FORMAT, "collections": collections}


def _fields(
    model: type[Embedded], prefix: str = "", seen: tuple[type[Embedded], ...] = ()
) -> Iterator[tuple[str, dict[str, Any]]]:
    for field in metadata(model).fields.values():
        path = prefix + field.bson_name
        if path == "_id":
            continue
        yield path, {"type": _type(field.annotation), "required": not field.has_default}
        if field.embedded is not None and field.embedded not in (*seen, model):
            inner = f"{path}." if embeds_one(field) else f"{path}.*."
            yield from _fields(field.embedded, inner, (*seen, model))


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
