"""Data that must exist, such as roles or examples to develop with.

A seed is not a migration: it uses the current models and can be repeated, unless it says that it
runs once. It only adds or updates what it declares, and never removes anything.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from itertools import batched
from pathlib import Path
from typing import Any, Literal

from bson import encode as to_bson
from odeem import Contract, FieldRef, Model, OdeemContext, materialize, metadata
from odeem.codec import decode, encode, same_bson, utc_ms
from odeem.context import CODEC, Document, Scope
from odeem.errors import NotFoundError
from odeem.meta import FieldMeta, kind_condition
from pydantic import ValidationError
from pymongo.errors import BulkWriteError

from .environment import is_name, read_environment
from .errors import (
    ChangedSeedError,
    DuplicateValuesError,
    EnvironmentMismatchError,
    InvalidSeedError,
    Note,
    SeedWriteError,
    explain,
)
from .files import description_of, load_module
from .models import field_names
from .runner import locked, outside_transaction, record
from .steps import RESERVED, SEEDS, durable

_BATCH = 500
_EVERYWHERE = "*"


@dataclass(frozen=True, slots=True, init=False)
class Seed[M: Model]:
    """Documents of one model that must exist.

    `key` has the fields that tell whether a document is already there; by default, the `id`. The
    collection must have a unique index on them, or another writer could add the same one. The
    ones that exist are left alone, unless `update` has fields: those get the value that the seed
    gives, and the rest are kept. `update=True` means all the ones that it gives, and fails if one
    of them is or has an `Internal()` field, such as a password: that has to be named.
    """

    model: type[M]
    documents: Callable[[], Iterable[M | Contract[M]]]
    key: tuple[str, ...]
    update: bool | tuple[str, ...]

    def __init__(
        self,
        model: type[M],
        documents: Iterable[M | Contract[M]] | Callable[[], Iterable[M | Contract[M]]],
        *,
        key: Sequence[FieldRef[M, Any]] = (),
        update: bool | Sequence[FieldRef[M, Any]] = False,
    ) -> None:
        """Each document is an instance or a contract, as in `Model.insert()`.

        `documents` may be a function, to create them only when the seed runs.
        """
        if model.__odeem_collection__ in RESERVED:
            raise InvalidSeedError(f"{model.__name__}: its collection belongs to odeem-migrations")
        if model.__odeem_root__ is not None and model.__odeem_kind__ is None:
            raise InvalidSeedError(f"{model.__name__}: use one seed for each of its kinds")
        names = _names(model, "key", key) or ("id",)
        updated = update if isinstance(update, bool) else _names(model, "update", update)
        if not isinstance(updated, bool):
            _check_updated(model, updated, names)
        if isinstance(documents, Iterable):
            # A generator can be read only once, and a seed may run again.
            kept = tuple(documents)

            def create() -> Iterable[M | Contract[M]]:
                return kept
        else:
            create = documents
        for attribute, value in (
            ("model", model),
            ("documents", create),
            ("key", names),
            ("update", updated),
        ):
            object.__setattr__(self, attribute, value)


@dataclass(frozen=True, slots=True, init=False)
class SeedGroup:
    """Seeds that run together under an `id`, which is the name of their file.

    With `environments`, such as `["dev", "test"]`, they only run in a database that is recorded as
    one of them. `["*"]` is everywhere.

    With `once`, they do not run again in a database where they finished, so they do not bring back
    what someone deleted. If they stopped halfway, the next run goes over all of them again.
    """

    id: str
    seeds: tuple[Seed[Any], ...]
    environments: tuple[str, ...]
    once: bool
    description: str

    def __init__(
        self,
        id: str,
        *seeds: Seed[Any],
        environments: Iterable[str],
        once: bool = False,
        description: str = "",
    ) -> None:
        if not id or not seeds or not all(isinstance(seed, Seed) for seed in seeds):
            raise InvalidSeedError(f"{id or 'A group'}: it needs an id and a list of seeds")
        if isinstance(environments, str):
            raise InvalidSeedError(f"{id}: `environments` is a list of names")
        environments = tuple(environments)
        if not environments:
            raise InvalidSeedError(
                f'{id}: `environments` says where it runs: ["*"] is everywhere, ["dev"] only there'
            )
        if environments != (_EVERYWHERE,) and not all(map(is_name, environments)):
            raise InvalidSeedError(
                f'{id}: `environments` is ["*"] alone, or names with only a-z, 0-9, `_` and `-`'
            )
        if not isinstance(once, bool):
            raise InvalidSeedError(f"{id}: `once` is True or False")
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "seeds", seeds)
        object.__setattr__(self, "environments", environments)
        object.__setattr__(self, "once", once)
        object.__setattr__(self, "description", description)


@dataclass(frozen=True, slots=True)
class SeedResult:
    """What a group added and updated, and how many documents already were as it says."""

    id: str
    inserted: int
    updated: int
    unchanged: int
    skipped: Literal["environment", "finished"] | None = None
    """Why it did not run: it is for other environments, or it runs once and already finished."""


def load_seeds(directory: str | Path) -> tuple[SeedGroup, ...]:
    """Read every Python file of a directory, except those that start with `_`, by name.

    Each one is a module with a list named `seeds`, `environments`, and optionally `once`.
    """
    folder = Path(directory)
    if not folder.is_dir():
        raise InvalidSeedError(f"There is no directory {str(folder)!r}")
    groups = []
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith("_"):
            continue
        module = load_module(path)
        if not isinstance(module.get("seeds"), (list, tuple)):
            raise InvalidSeedError(f"{path.name}: it needs a list named `seeds`")
        groups.append(
            SeedGroup(
                path.stem,
                *module["seeds"],
                environments=module.get("environments", ()),
                once=module.get("once", False),
                description=description_of(module),
            )
        )
    return tuple(groups)


async def seed(
    groups: Iterable[SeedGroup],
    *,
    environment: str | None = None,
    only: Iterable[str] = (),
    accept_edits: Iterable[str] = (),
    dry_run: bool = False,
    using: OdeemContext | None = None,
) -> tuple[SeedResult, ...]:
    """Add what is missing, and update what the seeds say must be updated.

    The groups for some environments only run if the database is recorded as one of them; see
    `set_environment()`. `environment` only checks it: if the record is not that, nothing runs.
    `only` has the ids to run. Every document of every group is validated before writing any.

    A group with `once` that was edited after it started is refused, because what it already did
    may not fit with the rest. `accept_edits` has the ids where you know that it does.

    With `dry_run` it counts what it would do, without writing or taking the lock. It does run the
    functions that create the documents, and cannot foresee what MongoDB would reject.
    """
    declared: dict[str, SeedGroup] = {}
    for group in groups:
        if group.id in declared:
            raise InvalidSeedError(f"{group.id}: two groups have the same id")
        declared[group.id] = group
    wanted, accepted = _known(declared, only), _known(declared, accept_edits)
    async with outside_transaction(using) as scope:

        async def work() -> tuple[SeedResult, ...]:
            current = await read_environment(scope)
            _check_environment(current, environment, [declared[id] for id in wanted])
            selected = [group for id, group in declared.items() if not wanted or id in wanted]
            results = {g.id: SeedResult(g.id, 0, 0, 0, "environment") for g in selected}
            prepared: dict[str, list[tuple[Seed[Any], list[_Prepared]]]] = {}
            for group in selected:
                if group.environments == (_EVERYWHERE,) or current in group.environments:
                    results[group.id] = SeedResult(group.id, 0, 0, 0)
                    prepared[group.id] = []
                    for found in group.seeds:
                        with _noting(group, found):
                            prepared[group.id].append((found, _prepare(found)))
            digests = {id: _digest(prepared[id]) for id in prepared if declared[id].once}
            for id in await _finished(scope, digests, accepted):
                results[id] = SeedResult(id, 0, 0, 0, "finished")
                del prepared[id]
            for id, seeds in prepared.items():
                for found, _ in seeds:
                    with _noting(declared[id], found):
                        await _check_key(scope, found)
            for id, seeds in prepared.items():
                try:
                    if id not in digests or dry_run:
                        await _run_group(scope, declared[id], seeds, dry_run, results)
                        continue
                    start = {
                        "$set": {"digest": digests[id]},
                        "$setOnInsert": {"started_at": datetime.now(UTC)},
                    }
                    await record(scope, SEEDS, id, start)
                    await _run_group(scope, declared[id], seeds, dry_run, results)
                    await record(scope, SEEDS, id, {"$currentDate": {"finished_at": True}})
                except Exception as error:
                    for result in results.values():
                        if result.inserted or result.updated:
                            done = f"{result.inserted} added, {result.updated} updated"
                            error.add_note(Note(f"Already done in {result.id!r}: {done}"))
                    raise
            return tuple(results.values())

        return await (work() if dry_run else locked(scope, work))


def _known(declared: Mapping[str, SeedGroup], ids: Iterable[str]) -> set[str]:
    found = {ids} if isinstance(ids, str) else set(ids)
    if unknown := sorted(found - declared.keys()):
        raise InvalidSeedError(f"There is no seed {', '.join(unknown)}")
    return found


def _check_environment(
    current: str | None, expected: str | None, wanted: Iterable[SeedGroup]
) -> None:
    """Fail if what was asked for is not for this database."""
    now = (
        "this database has none recorded; do it with `odeem-migrations environment NAME`"
        if current is None
        else f"this database is {current!r}"
    )
    if expected is not None and expected != current:
        raise EnvironmentMismatchError(f"Nothing was run for {expected!r}: {now}")
    for group in wanted:
        if group.environments != (_EVERYWHERE,) and current not in group.environments:
            names = ", ".join(group.environments)
            raise EnvironmentMismatchError(
                f"{group.id}: it is only for the environments {names}, and {now}"
            )


async def _finished(scope: Scope, digests: Mapping[str, str], accepted: set[str]) -> list[str]:
    """Return which of the groups that run once are done. Fail if one was edited."""
    if not digests:
        return []
    finished = []
    async with durable(scope, SEEDS).find({"_id": {"$in": list(digests)}}) as cursor:
        async for entry in cursor:
            id, edited = entry["_id"], entry.get("digest") != digests[entry["_id"]]
            if "finished_at" in entry:
                if edited:
                    raise ChangedSeedError(
                        f"{id}: it runs once and it already did, but it was edited afterwards; "
                        "restore it and write another one"
                    )
                finished.append(id)
            elif edited and id not in accepted:
                raise ChangedSeedError(
                    f"{id}: it was edited after it started here; restore it, or accept the edit by "
                    "its id if what is already done is still right"
                )
    return finished


def _digest(seeds: Iterable[tuple[Seed[Any], list[_Prepared]]]) -> str:
    """Hash of what identifies the documents, by its stored names.

    Not of their other values: a date, or the hash of a password, is another one in each run.
    """
    content = []
    for found, items in seeds:
        model: type[Model] = found.model
        fields = metadata(model).fields
        update = found.update
        content.append(
            {
                "collection": model.__odeem_collection__,
                "kind": kind_condition(model),
                "key": [fields[name].bson_name for name in found.key],
                "update": update
                if isinstance(update, bool)
                else sorted(fields[name].bson_name for name in update),
                "documents": sha256(
                    b"".join(
                        sorted(to_bson({"key": list(i.key)}, codec_options=CODEC) for i in items)
                    )
                ).digest(),
            }
        )
    return sha256(to_bson({"seeds": content}, codec_options=CODEC)).hexdigest()


def _names(model: type[Model], option: str, refs: Iterable[Any]) -> tuple[str, ...]:
    names: list[str] = []
    # A field alone can also be iterated, but not usefully.
    for ref in (None,) if isinstance(refs, FieldRef) or not isinstance(refs, Iterable) else refs:
        if not isinstance(ref, FieldRef) or ref.model is not model or len(ref.path) != 1:
            raise InvalidSeedError(f"{model.__name__}: `{option}` is a list of its own fields")
        names.append(ref.path[0])
    return tuple(names)


def _check_updated(model: type[Model], names: tuple[str, ...], key: tuple[str, ...]) -> None:
    if not names or len(set(names)) < len(names):
        raise InvalidSeedError(f"{model.__name__}: `update` names each field once, at least one")
    fields = metadata(model).fields
    for name in names:
        if name == "id" or name in key or fields[name].managed is not None:
            raise InvalidSeedError(
                f"{model.__name__}: `update` cannot have {name}, which identifies the document or "
                "is managed by Odeem"
            )


def _has_internal(field: FieldMeta) -> bool:
    """Tell whether it is `Internal()`, or embeds something that is, at any depth."""
    waiting, seen = [field], set[type[Any]]()
    while waiting:
        found = waiting.pop()
        if found.internal:
            return True
        for model in found.embedded_models:
            if model not in seen:
                seen.add(model)
                waiting += metadata(model).fields.values()
    return False


@contextmanager
def _noting(group: SeedGroup, found: Seed[Any]) -> Generator[None]:
    try:
        yield
    except ValidationError as error:
        model: type[Model] = found.model
        problem = InvalidSeedError(explain(error, field_names(model)))
        problem.add_note(Note(f"In seed {group.id!r}"))
        raise problem from None
    except Exception as error:
        error.add_note(Note(f"In seed {group.id!r}, model {found.model.__name__}"))
        raise


async def _check_key(scope: Scope, found: Seed[Any]) -> None:
    """Fail unless MongoDB prevents two documents with the same key.

    The lock only stops other seeds and migrations, not the application.
    """
    if found.key == ("id",):
        return
    model: type[Model] = found.model
    fields = metadata(model).fields
    paths = {fields[name].bson_name for name in found.key}
    kind = kind_condition(model)
    async with await durable(scope, model.__odeem_collection__).list_indexes() as cursor:
        async for index in cursor:
            where = index.get("partialFilterExpression")
            covers = where is None or (kind is not None and same_bson(dict(where), kind))
            if index.get("unique") and covers and paths.issuperset(index["key"]):
                return
    raise InvalidSeedError(
        f"{model.__name__}: the collection needs a unique index on {', '.join(found.key)}, "
        "which is the key of the seed; declare it and run `odeem-migrations indexes --create`"
    )


async def _run_group(
    scope: Scope,
    group: SeedGroup,
    seeds: Iterable[tuple[Seed[Any], list[_Prepared]]],
    dry_run: bool,
    results: dict[str, SeedResult],
) -> None:
    """Run its seeds, and keep in `results` what each one that ends has done."""
    for found, items in seeds:
        with _noting(group, found):
            inserted, updated, unchanged = await _run(scope, found, items, dry_run)
        before = results[group.id]
        results[group.id] = SeedResult(
            group.id,
            before.inserted + inserted,
            before.updated + updated,
            before.unchanged + unchanged,
        )


async def _run(
    scope: Scope, found: Seed[Any], items: list[_Prepared], dry_run: bool
) -> tuple[int, int, int]:
    inserted = updated = 0
    for batch in batched(items, _BATCH, strict=False):
        missing, outdated = await _compare(scope, found, batch)
        if not dry_run:
            await _insert(scope, found.model, missing)
            await _update(scope, found.model, outdated)
        inserted += len(missing)
        updated += len(outdated)
    return inserted, updated, len(items) - inserted - updated


type _Key = tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class _Prepared:
    key: _Key
    entity: Model
    document: Document
    given: tuple[str, ...]
    """Fields to update, without the identity and those that Odeem manages."""


def _prepare(found: Seed[Any]) -> list[_Prepared]:
    """Validate everything before writing anything."""
    model: type[Model] = found.model
    names = found.key
    fields = metadata(model).fields
    update = found.update
    updated = {
        name
        for name, field in fields.items()
        if (name in update if isinstance(update, tuple) else update)
        and name != "id"
        and field.managed is None
    }
    # Writing them again could bring back the first password, so it has to be on purpose.
    unnamed = {name for name in updated if _has_internal(fields[name])} if update is True else set()
    prepared: dict[_Key, _Prepared] = {}
    now = utc_ms(datetime.now(UTC))
    for data in found.documents():
        if isinstance(data, Contract):
            given = data.provided().keys() & data.model_fields_set
            entity: Model = materialize(model, data, now=now, internal={})
        elif type(data) is model:
            given = data.model_fields_set
            entity = data
        else:
            raise InvalidSeedError(f"{model.__name__}: a seed has its instances or contracts")
        document = encode(
            model.model_validate(decode(model, encode(entity)), by_alias=False, by_name=True)
        )
        key = tuple(document[fields[name].bson_name] for name in names)
        # A generated key would be another one in the next run, and add the document again.
        if None in key or not given.issuperset(names):
            raise InvalidSeedError(
                f"{model.__name__}: give every document a value for {', '.join(names)}, or tell "
                "in `key` which fields identify it"
            )
        try:
            repeated = key in prepared
        except TypeError:
            raise InvalidSeedError(
                f"{model.__name__}: a list or a document cannot be a key"
            ) from None
        if repeated:
            raise InvalidSeedError(f"{model.__name__}: two documents have the same key")
        if internal := sorted(unnamed & given):
            raise InvalidSeedError(
                f"{model.__name__}: `update=True` would also write {', '.join(internal)}, which is "
                "or has an internal field; list in `update` the fields to write"
            )
        prepared[key] = _Prepared(key, entity, document, tuple(updated & given))
    return list(prepared.values())


async def _compare(
    scope: Scope, found: Seed[Any], batch: Sequence[_Prepared]
) -> tuple[list[Document], list[tuple[Any, _Prepared]]]:
    """Return the documents to insert, and the stored ids to update with what they need."""
    model: type[Model] = found.model
    fields = metadata(model).fields
    paths = [fields[name].bson_name for name in found.key]
    if len(paths) == 1:
        query: Document = {paths[0]: {"$in": [item.key[0] for item in batch]}}
    else:
        query = {
            "$or": [
                {path: {"$eq": value} for path, value in zip(paths, item.key, strict=True)}
                for item in batch
            ]
        }
    query |= kind_condition(model) or {}
    projection = None
    if found.update is not True:
        updated = [fields[name].bson_name for name in found.update or ()]
        projection = dict.fromkeys([*paths, *updated], 1)
    stored: dict[tuple[Any, ...], Document] = {}
    collection = durable(scope, model.__odeem_collection__)
    async with collection.find(query, projection) as cursor:
        async for document in cursor:
            key = tuple(document.get(path) for path in paths)
            if any(isinstance(value, (list, dict)) for value in key):
                continue  # MongoDB also matches a list that contains the value.
            stored[key] = document
    missing = [item.document for item in batch if item.key not in stored]
    outdated = []
    if found.update:
        for item in batch:
            before = stored.get(item.key)
            if before is not None and any(
                name not in before or not same_bson(before[name], item.document[name])
                for name in (fields[field].bson_name for field in item.given)
            ):
                outdated.append((before["_id"], item))
    return missing, outdated


async def _insert(scope: Scope, model: type[Model], documents: list[Document]) -> None:
    if not documents:
        return
    try:
        await durable(scope, model.__odeem_collection__).insert_many(documents, ordered=False)
    except BulkWriteError as error:
        failed = (error.details or {}).get("writeErrors", ())
        if not failed:
            raise
        # Without the cause, whose message has the rejected values.
        codes = sorted({e.get("code") for e in failed})
        if codes != [11000]:
            raise SeedWriteError(
                f"{model.__name__}: MongoDB rejected {len(failed)} documents, with the codes "
                f"{', '.join(map(str, codes))}; the others were added"
            ) from None
        fields = ", ".join(failed[0].get("keyPattern", {})) or "a unique index"
        raise DuplicateValuesError(
            f"{model.__name__}: {len(failed)} documents repeat the value of {fields}, which "
            "another document already has; the others were added"
        ) from None


async def _update(scope: Scope, model: type[Any], outdated: list[tuple[Any, _Prepared]]) -> None:
    """Change them as the application would, so that revisions and dates are kept right."""
    if not outdated:
        return
    items = {decode(model, {"_id": id})["id"]: item for id, item in outdated}
    found = await model.find().where(model.id.in_(items)).to_list(using=scope.context)
    for entity in found:
        item = items[entity.id]
        for name in item.given:
            setattr(entity, name, getattr(item.entity, name))
    if len(found) < len(items):
        raise NotFoundError(f"{model.__name__}: a document was removed while the seed was running")
    await model.save_many(found, using=scope.context)
