"""Writes of a whole instance: `save()` sends its changes, `replace()` the full document."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from typing import Any

import bson
from bson.raw_bson import RawBSONDocument
from pydantic import ValidationError
from pymongo import UpdateOne
from pymongo.errors import ClientBulkWriteException, WriteConcernError, WriteError
from pymongo.results import ClientBulkWriteResult

from .codec import decode, embeds_one, encode, same_bson, unknown_paths, utc_ms, validate_decoded
from .context import CODEC, OdeemContext, Scope, operation
from .errors import (
    InvalidQueryError,
    NotFoundError,
    NotLoadedError,
    OdeemError,
    RevisionConflictError,
    StaleDocumentError,
    UnknownFieldsError,
)
from .meta import FieldMeta, has_validators, kind_condition, metadata, require_kind
from .model import Embedded, Model
from .query import UpdateCommand, partial_write, write_concern_error, write_errors
from .state import Snapshot, kept_by, restore, snapshot_of

type Document = dict[str, Any]


def _bytes(document: Mapping[str, Any]) -> bytes:
    return bson.encode(document, codec_options=CODEC)


@dataclass(slots=True)
class _Diff:
    changes: Document = field(default_factory=dict)
    """New value of each changed BSON path."""
    parents: list[str] = field(default_factory=list)
    """Subdocuments that are written into, so they must still exist."""
    variants: Document = field(default_factory=dict)
    """Conditions so that those subdocuments are still the same variant of their union."""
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
    guarded: bool,
    prefix: str = "",
) -> Document:
    """Collect the changes and return `stored` with them applied.

    `guarded`: a revision prevents that another write completes a value nobody has validated.
    """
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
            and (inner := _same_model(meta, before, after)) is not None
            and (guarded or not _validated_whole(model, meta.name))
        ):
            diff.parents.append(path)
            if meta.variants is not None:
                key = f"{path}.{meta.variants.bson_name}"
                diff.variants[key] = meta.variants.condition((inner,))
            result[name] = _diff(inner, current, before, after, diff, guarded, f"{path}.")
            continue
        _refuse_loss(model, path, unknown_paths(meta.validation_type, current))
        diff.changes[path] = result[name] = after
    if len(diff.changes) > count and metadata(model).model_validators:
        diff.validated.append(model)
    return result


@cache
def _validated_whole(model: type[Embedded], name: str) -> bool:
    """Whether an embedded field has validators, which only see the complete value."""
    meta = metadata(model)[name]
    return bool(meta.method_validators) or has_validators(meta.validation_type)


def _same_model(
    meta: FieldMeta, before: Mapping[str, Any], after: Mapping[str, Any]
) -> type[Embedded] | None:
    """Model of a subdocument, or `None` if it changed to another variant."""
    if meta.variants is None:
        return meta.embedded
    model = meta.variants.of(after)
    return model if meta.variants.of(before) is model else None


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
    values: Document = encode(validate_decoded(model, decode(model, snapshot.stored)))
    return values


def _validated(entity: Model) -> Document:
    """Run every validator on the current state, and return it encoded.

    The values that the validators normalize are brought back to the entity.
    """
    model = type(entity)
    before: Document = encode(entity)
    valid = validate_decoded(model, decode(model, before))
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


def _identity(model: type[Model], new: Mapping[str, Any]) -> Document:
    """Filter for the document of an entity, which must still be of its model."""
    return {"_id": {"$eq": new["_id"]}, **(kind_condition(model) or {})}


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
    revision = _revision(model)
    stored = _diff(model, snapshot.stored, old, new, diff, revision is not None)
    if not diff.changes:
        return None
    if diff.validated and revision is None:
        names = ", ".join(sorted({m.__name__ for m in diff.validated}))
        raise InvalidQueryError(
            f"{model.__name__}: {names} has a @model_validator, and a concurrent write could "
            "break it; add a field with Revision(), or use replace()"
        )

    conditions = _identity(model, new)
    conditions |= {path: {"$type": "object"} for path in diff.parents}
    conditions |= diff.variants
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
    previous = kept_by(entity)
    values = {name: vars(entity)[name] for name in managed}

    def undo() -> None:
        vars(entity).update(values)
        restore(entity, previous)

    vars(entity).update(managed)
    restore(entity, snapshot)
    scope.on_abort(undo)


async def save(entity: Model, using: OdeemContext | None) -> bool:
    async with operation(using) as scope:
        plan = _plan(entity, datetime.now(UTC))
        if plan is None:
            return False
        await _send_one(scope, type(entity), plan.command)
        _commit(entity, scope, plan.snapshot, plan.managed)
    return True


async def _send_one(scope: Scope, model: type[Model], command: UpdateCommand) -> None:
    collection = scope.collection(command.collection)
    # Never an upsert: it would bring back a deleted document, and incomplete.
    result = await collection.update_one(command.filter, command.update, session=scope.session)
    if not result.matched_count:
        identity = _identity(model, {"_id": command.filter["_id"]["$eq"]})
        stored = await collection.find_one(identity, session=scope.session)
        raise _mismatch(model, command.filter, stored)


async def save_many[E: Model](
    model: type[E], entities: Iterable[E], using: OdeemContext | None
) -> int:
    async with operation(using) as scope:
        now = datetime.now(UTC)
        plans: dict[int, tuple[E, _Plan]] = {}
        seen: set[bytes] = set()
        for index, entity in enumerate(entities):
            if (
                not isinstance(entity, model)
                or entity.__odeem_collection__ != model.__odeem_collection__
            ):
                raise InvalidQueryError(f"save_many(): not an entity of {model.__name__}")
            try:
                plan = _plan(entity, now)
            except (ValidationError, OdeemError) as error:
                error.add_note(f"In entity {index} of save_many(). Nothing was written.")
                raise
            if plan is None:
                continue
            identity = _bytes(plan.command.filter["_id"])
            if identity in seen:
                raise InvalidQueryError(
                    f"{model.__name__}: entity {index} of save_many() has the same identity as "
                    "a previous one, and both have changes"
                )
            seen.add(identity)
            plans[index] = entity, plan
        if not plans:
            return 0
        commands = {i: (type(entity), plan.command) for i, (entity, plan) in plans.items()}
        if await _reports_each_write(scope):
            written, failed, unconfirmed = await _send_together(scope, commands)
        else:
            written, failed = await _send_in_turn(scope, commands)
            unconfirmed = None
        for index in written:
            entity, plan = plans[index]
            _commit(entity, scope, plan.snapshot, plan.managed)
    if failed:
        saved = [plans[index][0] for index in written]
        raise partial_write(model, len(plans), saved, failed, unconfirmed) from unconfirmed
    return len(written)


async def _reports_each_write(scope: Scope) -> bool:
    """Whether one command can tell which of its updates found their document.

    Older servers only give the total: a conflict could not be attributed to an entity.
    """
    client = scope.context.database.client
    if client.options.auto_encryption_opts is not None:
        return False
    hello = await client.admin.command("hello")
    return bool(hello["maxWireVersion"] >= 25)  # MongoDB 8.0


async def _send_in_turn(
    scope: Scope, commands: Mapping[int, tuple[type[Model], UpdateCommand]]
) -> tuple[list[int], dict[int, Exception]]:
    written: list[int] = []
    failed: dict[int, Exception] = {}
    for index, (model, command) in commands.items():
        try:
            await _send_one(scope, model, command)
        except OdeemError as error:
            failed[index] = error
        except WriteError as error:
            failed[index] = error
            if scope.session is not None:
                # MongoDB has aborted the transaction: nothing remains written.
                return [], failed
        else:
            written.append(index)
    return written, failed


async def _send_together(
    scope: Scope, commands: Mapping[int, tuple[type[Model], UpdateCommand]]
) -> tuple[list[int], dict[int, Exception], WriteConcernError | None]:
    database = scope.context.database
    client = database.client
    # This command takes its options from the client, not from the database of the context.
    direct = client.codec_options.uuid_representation == CODEC.uuid_representation
    operations = [
        UpdateOne(
            command.filter if direct else RawBSONDocument(_bytes(command.filter)),
            command.update if direct else RawBSONDocument(_bytes(command.update)),
            namespace=f"{database.name}.{command.collection}",
        )
        for _, command in commands.values()
    ]
    positions = list(commands)
    failed: dict[int, Exception] = {}
    unconfirmed: WriteConcernError | None = None
    driver_error: ClientBulkWriteException | None = None
    try:
        result: ClientBulkWriteResult | None = await client.bulk_write(
            operations,
            session=scope.session,
            ordered=False,
            verbose_results=True,
            write_concern=None if scope.session else database.write_concern,
        )
    except ClientBulkWriteException as error:
        if error.error is not None:
            raise error.error from None
        failed = write_errors({positions[e["idx"]]: e for e in error.details["writeErrors"]})
        unconfirmed = write_concern_error(error.details)
        if not failed and unconfirmed is None:
            raise
        if scope.session is not None and failed:
            return [], failed, None
        result, driver_error = error.partial_result, error
    updates = result.update_results if result else {}
    written = [positions[i] for i, update in updates.items() if update.matched_count]
    if missed := [positions[i] for i, update in updates.items() if not update.matched_count]:
        identities = [commands[index][1].filter["_id"]["$eq"] for index in missed]
        found = scope.collection(commands[missed[0]][1].collection).find(
            {"_id": {"$in": identities}}, session=scope.session
        )
        stored = {_bytes({"_id": d["_id"]}): d for d in await found.to_list()}
        for index, identity in zip(missed, identities, strict=True):
            document = stored.get(_bytes({"_id": identity}))
            model, command = commands[index]
            own = kind_condition(model) or {}
            if document and any(document.get(k) != v["$eq"] for k, v in own.items()):
                document = None  # Another model of the collection has taken its identity.
            failed[index] = _mismatch(model, command.filter, document)
    if driver_error is not None and not failed:
        raise driver_error  # Everything was stored, but not with the write concern asked for.
    return sorted(written), dict(sorted(failed.items())), unconfirmed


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
        f"{model.__name__}: a subdocument with changes no longer exists, or is now another "
        "variant; read it again"
    )


def _conflict(model: type[Model]) -> RevisionConflictError:
    return RevisionConflictError(
        f"{model.__name__}: the document was modified after it was read; read it again"
    )


async def replace(entity: Model, drop_unknown: bool, using: OdeemContext | None) -> None:
    model = type(entity)
    require_kind(model)
    async with operation(using) as scope:
        new = _validated(entity)
        snapshot = snapshot_of(entity)
        if snapshot is not None:
            _refuse_managed_changes(model, _values(model, snapshot), new)
        collection = scope.collection(model.__odeem_collection__)
        identity = _identity(model, new)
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
