"""Writes the file of a new migration, empty or from what changed in the models.

A draft never guesses: what the models do not say is a `TODO` that prevents loading the file.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from odeem import Model

from .errors import InvalidMigrationError
from .migration import FILE
from .models import FORMAT, describe

SNAPSHOT = "models.json"
# How MongoDB names what each type stores. It tells the documents that a change of type has left.
_BSON = {
    "str": ["string"], "int": ["int", "long"], "float": ["double"], "bool": ["bool"],
    "datetime": ["date"], "ObjectId": ["objectId"], "UUID": ["binData"], "bytes": ["binData"],
    "Decimal": ["decimal"], "object": ["object"],
}  # fmt: skip
_EMPTY = '''\
"""{title}."""

from odeem_migrations import AddField, DropField, DropIndex, Rename, Run, Transform, Update

# Ids that must be applied before, such as "0001_first". Without them it can be applied on its own.
requires = []

# If the model has Revision(), give its field to each step: revision="revision".
up = []

# Steps that undo it. AddField and Rename do not need them.
# down = []
'''


_EMPTY_SEED = '''\
"""{title}."""

from odeem_migrations import Seed

# Where it runs: ["*"] is everywhere, and ["dev", "test"] only there. It cannot be empty.
environments = []

# Run it only once in each database, so that it does not bring back what someone deletes.
# once = True

# Seed(Role, [Role(id="admin", name="Administrator")])
seeds = []
'''


@dataclass(slots=True)
class _Changes:
    expand: list[str] = field(default_factory=list)
    """Steps that keep the old data."""
    remove: list[str] = field(default_factory=list)
    """Steps that lose it, which go in a migration of their own."""
    notes: list[str] = field(default_factory=list)


def new_migration(directory: str | Path, name: str) -> Path:
    """Create an empty migration with the next number, and return its path."""
    folder = Path(directory)
    path = folder / f"{_next(folder):04}_{_slug(name)}.py"
    folder.mkdir(parents=True, exist_ok=True)
    _write(path, _EMPTY.format(title=_title(name)))
    return path


def new_seed(directory: str | Path, name: str) -> Path:
    """Create an empty seed, and return its path."""
    folder = Path(directory)
    path = folder / f"{_slug(name)}.py"
    folder.mkdir(parents=True, exist_ok=True)
    _write(path, _EMPTY_SEED.format(title=_title(name)))
    return path


def draft_migrations(
    directory: str | Path, name: str, models: Iterable[type[Model]]
) -> tuple[Path, ...]:
    """Draft what the models changed since the last call, and return the files it created.

    `models.json`, in the same directory, keeps what the models were. The first call only creates
    it. What removes data goes in a second migration, to be applied when no code uses it.
    """
    folder = Path(directory)
    snapshot = folder / SNAPSHOT
    current = describe(models)
    created: list[Path] = []
    if snapshot.exists():
        previous = json.loads(snapshot.read_text())
        if previous.get("format") != FORMAT:
            raise InvalidMigrationError(f"{snapshot.name} has a format this version cannot read")
        changes = _compare(previous["collections"], current["collections"])
        number, slug = _next(folder), _slug(name)
        # Without steps, a note about a rename still needs a file to be read in.
        parts = [("", changes.expand, changes.notes)] if changes.expand or changes.notes else []
        if changes.remove:
            parts.append(("_cleanup" if parts else "", changes.remove, []))
        for suffix, steps, notes in parts:
            requires = [created[0].stem] if created else []
            path = folder / f"{number + len(created):04}_{slug}{suffix}.py"
            title = _title(name) + (": remove what is no longer used" if suffix else "")
            _write(path, _render(title, requires, steps, notes))
            created.append(path)
    folder.mkdir(parents=True, exist_ok=True)
    snapshot.write_text(json.dumps(current, indent=2) + "\n")
    return tuple(created)


def _compare(old: Mapping[str, Any], new: Mapping[str, Any]) -> _Changes:
    changes = _Changes()
    for name in sorted(old.keys() - new.keys()):
        changes.notes.append(
            f"No model uses the collection {name!r} any more. It is left as it is."
        )
    for name in sorted(old.keys() & new.keys()):
        _compare_fields(changes, name, old[name], new[name])
        before, after = old[name]["indexes"], new[name]["indexes"]
        for index, spec in before.items():
            if after.get(index) != spec:
                keys = [tuple(key) for key in spec["keys"]]
                changes.remove.append(f"DropIndex({name!r}, {index!r}, {keys!r})")
    return changes


def _compare_fields(
    changes: _Changes, name: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> None:
    old, new = before["fields"], after["fields"]
    # So that what was read before the change cannot be saved over it.
    revision = f", revision={after['revision']!r}" if after["revision"] else ""
    # The kinds that already have documents. A new one has none to migrate.
    kinds = set(before["kinds"])
    if (before["kind"] is None) != (after["kind"] is None):
        # Any stored document may become of any kind, or stop having one.
        every = after["kinds"] if after["kind"] else before["kinds"]
        old, new = _spread(old, every), _spread(new, every)
        kinds = set(every)
    if gone := sorted(kinds - set(after["kinds"]) - {None}, key=repr):
        if after["kind"]:
            names = ", ".join(map(repr, gone))
            changes.notes.append(f"No model is of the kind {names} any more, in {name!r}.")

    def inside(path: str, found: set[str]) -> bool:
        """An embedded document that appears or disappears brings its fields with it."""
        parts = path.split(".")
        return any(".".join(parts[:i]) in found for i in range(1, len(parts)))

    def step(path: str, needed: set[Any]) -> str:
        """Give a value to a field in the documents of some kinds."""
        if "*" in path:
            return _transform(name, path, revision)
        if path == after["revision"]:
            return f"AddField({name!r}, {path!r}, TODO)"
        if needed == kinds:
            return f"AddField({name!r}, {path!r}, TODO{revision})"
        some = sorted(needed, key=repr)
        only = {after["kind"] or before["kind"]: some[0] if len(some) == 1 else {"$in": some}}
        pending = {**only, path: {"$exists": False}}
        return f"Update({name!r}, pending={pending!r}, set={{{path!r}: TODO}}{revision})"

    added = set(new.keys() - old.keys())
    removed = set(old.keys() - new.keys())
    changed = {p for p in old.keys() & new.keys() if old[p]["type"] != new[p]["type"]}
    needs = {
        path: kinds & set(field["required"]) - set(old[path]["required"] if path in old else ())
        for path, field in new.items()
    }
    # The kind goes first, because the other steps may look for it.
    for path in sorted(new, key=lambda p: (p != after["kind"], p)):
        if inside(path, added | changed):
            continue
        for other in sorted(removed) if path in added else ():
            if old[other]["type"] == new[path]["type"] and _parent(other) == _parent(path):
                rename = f"Rename({name!r}, {other!r}, {path!r}{revision})"
                changes.notes.append(
                    f"If {other!r} is now {path!r}, use {rename} "
                    "instead of adding one and removing the other."
                )
        if needs[path]:
            changes.expand.append(step(path, needs[path]))
    for path in sorted(p for p in changed if not inside(p, changed)):
        if set(old[path]["type"].split(" | ")) <= set(new[path]["type"].split(" | ")):
            continue  # It accepts everything that it did.
        changes.notes.append(f"{path!r} was {old[path]['type']} and is {new[path]['type']}.")
        stored, wanted = _stored(old[path]["type"]), _stored(new[path]["type"])
        # Only a type that changes in MongoDB too tells apart the documents that are left.
        if "*" in path or not stored or not wanted or set(stored) & set(wanted):
            changes.expand.append(_transform(name, path, revision))
        else:
            pending = {path: {"$type": stored if len(stored) > 1 else stored[0]}}
            changes.expand.append(
                f"Update({name!r}, pending={pending!r}, set={{{path!r}: TODO}}{revision})"
            )
    for path in sorted(p for p in removed if not inside(p, removed | changed)):
        if "*" in path:
            changes.remove.append(_transform(name, path, revision))
        else:
            changes.remove.append(f"DropField({name!r}, {path!r}{revision})")
    for path in sorted(p for p in old.keys() & new.keys() if not inside(p, changed)):
        lost = sorted(
            kinds & set(after["kinds"]) & (set(old[path]["in"]) - set(new[path]["in"])), key=repr
        )
        if lost and after["kind"]:
            changes.notes.append(
                f"{path!r} is no longer in the kind {', '.join(map(repr, lost))} of {name!r}. "
                "Other kinds have it, so it is left as it is."
            )


def _spread(fields: Mapping[str, Any], kinds: list[Any]) -> dict[str, Any]:
    """Say of every kind what was said of a collection without them."""
    return {
        path: {
            "type": field["type"],
            **{k: kinds if None in field[k] else field[k] for k in ("in", "required")},
        }
        for path, field in fields.items()
    }


def _stored(description: str) -> list[str]:
    """How MongoDB names the types of a field, or nothing if one is not known."""
    names = [name for name in description.split(" | ") if name != "None"]
    if not all(name in _BSON for name in names):
        return []
    return [kind for name in names for kind in _BSON[name]]


def _transform(name: str, path: str, revision: str) -> str:
    whole = path.split(".")[0]
    return f"Transform({name!r}, pending=TODO, fields=[{whole!r}], apply=TODO{revision})  # {path}"


def _parent(path: str) -> str:
    return path.rpartition(".")[0]


def _render(title: str, requires: list[str], steps: list[str], notes: list[str]) -> str:
    names = {step.partition("(")[0] for step in steps} | (
        {"TODO"} if "TODO" in str(steps) else set()
    )
    lines = [f'"""{title}."""', ""]
    if names:
        lines += [f"from odeem_migrations import {', '.join(sorted(names, key=str.lower))}", ""]
    lines += [f"# {note}" for note in notes]
    lines += [f"requires = {json.dumps(requires)}", "", "up = ["]
    for step in steps:
        code, separator, comment = step.partition("  # ")
        lines.append(f"    {code},{separator}{comment}")
    return "\n".join([*lines, "]", ""])


def _next(folder: Path) -> int:
    files = folder.iterdir() if folder.is_dir() else ()
    return max((int(p.name.split("_")[0]) for p in files if FILE.fullmatch(p.name)), default=0) + 1


def _slug(name: str) -> str:
    slug = re.sub(r"\W+", "_", name.lower()).strip("_")
    if not slug:
        raise InvalidMigrationError("A migration needs a name")
    return slug


def _title(name: str) -> str:
    text = " ".join(re.sub(r"[\"\\_]+", " ", name).split())
    return text[:1].upper() + text[1:]


def _write(path: Path, text: str) -> None:
    with path.open("x") as file:
        file.write(text)
