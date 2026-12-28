"""Writes of a whole instance: `save()` sends its changes, `replace()` the full document."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .codec import decode, embeds_one, encode, same_bson, unknown_paths, utc_ms
from .context import OdeemContext, Scope, operation
from .errors import (
    InvalidQueryError,
    NotFoundError,
    NotLoadedError,
    RevisionConflictError,
    StaleDocumentError,
    UnknownFieldsError,
)
from .meta import FieldMeta, metadata
from .model import Embedded, Model
from .query import UpdateCommand
from .state import Snapshot, restore, snapshot_of

type Document = dict[str, Any]


@dataclass(slots=True)
class _Diff:
    changes: Document = field(default_factory=dict)
    """New value of each changed BSON path."""
    parents: list[str] = field(default_factory=list)
    """Subdocuments that are written into, so they must still exist."""
    validated: list[type[Embedded]] = field(default_factory=list)
    """Models with a `@model_validator` that are only partially written."""


@dataclass(frozen=True, slots=True)
class _Plan:
    command: UpdateCommand
    snapshot: Snapshot
    """State of the entity once the command has been applied."""
    managed: Document
    """New values of the managed fields, by Python name."""


def _diff(
    model: type[Embedded],
    stored: Mapping[str, Any],
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    diff: _Diff,
    prefix: str = "",
) -> Document:
    """Collect the changes and return `stored` with them applied."""
    result = dict(stored)
    count = len(diff.changes)
    for meta in metadata(model).fields.values():
        name = meta.bson_name
        before, after = old[name], new[name]
        if same_bson(before, after):
            continue
        path = prefix + name
        current = stored.get(name)
        # Without a stored subdocument, writing inside it would create an incomplete one.
        if (
            embeds_one(meta)
            and isinstance(current, dict)
            and isinstance(before, dict)
            and isinstance(after, dict)
        ):
            assert meta.embedded is not None
            diff.parents.append(path)
            result[name] = _diff(meta.embedded, current, before, after, diff, f"{path}.")
            continue
        _refuse_loss(model, path, unknown_paths(meta.annotation, current))
        diff.changes[path] = result[name] = after
    if len(diff.changes) > count and metadata(model).model_validators:
        diff.validated.append(model)
    return result


def _refuse_loss(model: type[Embedded], path: str, unknown: list[str]) -> None:
    if unknown:
        names = ", ".join(sorted({f"{path}.{u}" if path else u for u in unknown}))
        raise UnknownFieldsError(
            f"{model.__name__}: this write would erase stored fields that the model does not "
            f"declare: {names}"
        )


def _values(model: type[Model], snapshot: Snapshot) -> Mapping[str, Any]:
    if snapshot.values is not None:
        return snapshot.values
    values: Document = encode(model.model_validate(decode(model, snapshot.stored)))
    return values


def _validated(entity: Model) -> Document:
    """Run every validator on the current state, and return it encoded.

    The values that the validators normalize are brought back to the entity.
    """
    model = type(entity)
    before: Document = encode(entity)
    valid = model.model_validate(decode(model, before))
    after: Document = encode(valid)
    _normalize(entity, valid, before, after)
    return after


def _normalize(
    target: Embedded, source: Embedded, before: Mapping[str, Any], after: Mapping[str, Any]
) -> None:
    # Only what differs is assigned: code may hold references to nested objects.
    for meta in metadata(type(target)).fields.values():
        old, new = before[meta.bson_name], after[meta.bson_name]
        if same_bson(old, new):
            continue
        left, right = vars(target)[meta.name], vars(source)[meta.name]
        if isinstance(left, Embedded) and type(left) is type(right):
            _normalize(left, right, old, new)
        else:
            vars(target)[meta.name] = right


def _revision(model: type[Model]) -> FieldMeta | None:
    return next((f for f in metadata(model).fields.values() if f.managed == "revision"), None)


def _refuse_managed_changes(
    model: type[Model], old: Mapping[str, Any], new: Mapping[str, Any]
) -> None:
    for meta in metadata(model).fields.values():
        name = meta.bson_name
        if (meta.managed or name == "_id") and not same_bson(old[name], new[name]):
            raise InvalidQueryError(f"{model.__name__}.{meta.name} is managed by Odeem")


def _plan(entity: Model, now: datetime) -> _Plan | None:
    model = type(entity)
    snapshot = snapshot_of(entity)
    if snapshot is None:
        raise NotLoadedError(
            f"{model.__name__}: this instance was not read from MongoDB, so its changes are "
            "unknown; use the entity returned by insert() or find(), or replace()"
        )
    new = _validated(entity)
    old = _values(model, snapshot)
    _refuse_managed_changes(model, old, new)
    diff = _Diff()
    stored = _diff(model, snapshot.stored, old, new, diff)
    if not diff.changes:
        return None
    revision = _revision(model)
    if diff.validated and revision is None:
        names = ", ".join(sorted({m.__name__ for m in diff.validated}))
        raise InvalidQueryError(
            f"{model.__name__}: {names} has a @model_validator, and a concurrent write could "
            "break it; add a field with Revision(), or use replace()"
        )

    conditions: Document = {"_id": {"$eq": new["_id"]}}
    conditions |= {path: {"$type": "object"} for path in diff.parents}
    update: Document = {"$set": dict(diff.changes)}
    managed: Document = {}
    for meta in metadata(model).fields.values():
        name = meta.bson_name
        if meta.managed == "updated_at":
            managed[meta.name] = update["$set"][name] = stored[name] = utc_ms(now)
    if revision is not None:
        name = revision.bson_name
        # Documents older than the field have no revision until their first write.
        known = name in snapshot.stored
        conditions[name] = {"$eq": old[name]} if known else {"$exists": False}
        update["$inc"] = {name: 1}
        managed[revision.name] = stored[name] = old[name] + 1 if known else 1
    renamed = {metadata(model)[key].bson_name: value for key, value in managed.items()}
    return _Plan(
        UpdateCommand(model.__odeem_collection__, conditions, update),
        Snapshot(stored, {**new, **renamed}),
        managed,
    )


def save_command(entity: Model, *, now: datetime) -> UpdateCommand | None:
    """Command `save()` would send, or `None` without changes. Needs no context.

    Like `save()`, it validates the entity and normalizes its values in place.
    """
    plan = _plan(entity, now)
    return plan.command if plan else None


def _commit(entity: Model, scope: Scope, snapshot: Snapshot, managed: Mapping[str, Any]) -> None:
    """Record a successful write, undone if the surrounding transaction does not commit."""
    previous = snapshot_of(entity)
    values = {name: vars(entity)[name] for name in managed}

    def undo() -> None:
        vars(entity).update(values)
        restore(entity, previous)

    vars(entity).update(managed)
    restore(entity, snapshot)
    scope.on_abort(undo)


async def save(entity: Model, using: OdeemContext | None) -> bool:
    model = type(entity)
    async with operation(using) as scope:
        plan = _plan(entity, datetime.now(UTC))
        if plan is None:
            return False
        command = plan.command
        collection = scope.collection(command.collection)
        # Never an upsert: it would bring back a deleted document, and incomplete.
        result = await collection.update_one(command.filter, command.update, session=scope.session)
        if not result.matched_count:
            stored = await collection.find_one(
                {"_id": command.filter["_id"]}, session=scope.session
            )
            raise _mismatch(model, command.filter, stored)
        _commit(entity, scope, plan.snapshot, plan.managed)
    return True


def _mismatch(
    model: type[Model], conditions: Mapping[str, Any], stored: Mapping[str, Any] | None
) -> Exception:
    if stored is None:
        return NotFoundError(f"{model.__name__}: the document no longer exists")
    if revision := _revision(model):
        expected = conditions[revision.bson_name].get("$eq")
        if stored.get(revision.bson_name) != expected:
            return _conflict(model)
    return StaleDocumentError(
        f"{model.__name__}: a subdocument with changes no longer exists; read it again"
    )


def _conflict(model: type[Model]) -> RevisionConflictError:
    return RevisionConflictError(
        f"{model.__name__}: the document was modified after it was read; read it again"
    )


async def replace(entity: Model, drop_unknown: bool, using: OdeemContext | None) -> None:
    model = type(entity)
    async with operation(using) as scope:
        new = _validated(entity)
        snapshot = snapshot_of(entity)
        if snapshot is not None:
            _refuse_managed_changes(model, _values(model, snapshot), new)
        collection = scope.collection(model.__odeem_collection__)
        identity = {"_id": {"$eq": new["_id"]}}
        stored = await collection.find_one(identity, session=scope.session)
        if stored is None:
            raise NotFoundError(f"{model.__name__}: there is no document to replace")
        if not drop_unknown:
            _refuse_loss(model, "", unknown_paths(model, stored))

        managed: Document = {}
        now = utc_ms(datetime.now(UTC))
        for meta in metadata(model).fields.values():
            name = meta.bson_name
            if meta.managed == "updated_at":
                managed[meta.name] = new[name] = now
            elif meta.managed == "revision":
                if name in stored and stored[name] != new[name]:
                    raise _conflict(model)
                managed[meta.name] = new[name] = stored[name] + 1 if name in stored else 1
            elif meta.managed and name in stored:
                managed[meta.name] = new[name] = stored[name]

        # The checks above hold only for the document that was read.
        unchanged = {"$expr": {"$eq": ["$$ROOT", {"$literal": stored}]}}
        result = await collection.replace_one(identity | unchanged, new, session=scope.session)
        if not result.matched_count:
            raise StaleDocumentError(
                f"{model.__name__}: the document changed while it was being replaced; try again"
            )
        _commit(entity, scope, Snapshot(new, new), managed)
