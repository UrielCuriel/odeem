"""Data that must exist, such as roles or examples to develop with.

A seed is not a migration: it uses the current models, has no history and can be repeated. It only
adds or updates what it declares, and never removes anything.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path
from typing import Any

from odeem import Contract, FieldRef, Model, OdeemContext, materialize, metadata
from odeem.codec import decode, encode, same_bson, utc_ms
from odeem.context import Document, Scope
from odeem.errors import NotFoundError
from odeem.meta import kind_condition
from pydantic import ValidationError
from pymongo.errors import BulkWriteError

from .errors import DuplicateValuesError, InvalidSeedError, Note, SeedWriteError, explain
from .files import description_of, load_module
from .models import field_names
from .runner import locked, outside_transaction
from .steps import HISTORY, LOCK, durable

_BATCH = 500


@dataclass(frozen=True, slots=True, init=False)
class Seed[M: Model]:
    """Documents of one model that must exist.

    `key` has the fields that tell whether a document is already there; by default, the `id`. The
    collection must have a unique index on them, or another writer could add the same one. The
    ones that exist are left alone, or with `update` get the fields that the seed gives. The rest
    of their fields are kept.
    """

    model: type[M]
    documents: Callable[[], Iterable[M | Contract[M]]]
    key: tuple[str, ...]
    update: bool

    def __init__(
        self,
        model: type[M],
        documents: Iterable[M | Contract[M]] | Callable[[], Iterable[M | Contract[M]]],
        *,
        key: Sequence[FieldRef[M, Any]] = (),
        update: bool = False,
    ) -> None:
        """Each document is an instance or a contract, as in `Model.insert()`.

        `documents` may be a function, to create them only when the seed runs.
        """
        if model.__odeem_collection__ in (HISTORY, LOCK):
            raise InvalidSeedError(f"{model.__name__}: its collection belongs to the migrations")
        if model.__odeem_root__ is not None and model.__odeem_kind__ is None:
            raise InvalidSeedError(f"{model.__name__}: use one seed for each of its kinds")
        for field in key:
            if not isinstance(field, FieldRef) or field.model is not model or len(field.path) != 1:
                raise InvalidSeedError(f"{model.__name__}: `key` is a list of its own fields")
        names = tuple(field.path[0] for field in key) or ("id",)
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
            ("update", update),
        ):
            object.__setattr__(self, attribute, value)


@dataclass(frozen=True, slots=True, init=False)
class SeedGroup:
    """Seeds that run together under an `id`, which is the name of their file.

    With `environments`, such as `["dev", "test"]`, they only run when one of them is asked for.
    """

    id: str
    seeds: tuple[Seed[Any], ...]
    environments: tuple[str, ...]
    description: str

    def __init__(
        self,
        id: str,
        *seeds: Seed[Any],
        environments: Iterable[str] = (),
        description: str = "",
    ) -> None:
        if not id or not seeds or not all(isinstance(seed, Seed) for seed in seeds):
            raise InvalidSeedError(f"{id or 'A group'}: it needs an id and a list of seeds")
        if isinstance(environments, str):
            raise InvalidSeedError(f"{id}: `environments` is a list of names")
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "seeds", seeds)
        object.__setattr__(self, "environments", tuple(environments))
        object.__setattr__(self, "description", description)


@dataclass(frozen=True, slots=True)
class SeedResult:
    """What a group added and updated, and how many documents already were as it says."""

    id: str
    inserted: int
    updated: int
    unchanged: int


def load_seeds(directory: str | Path) -> tuple[SeedGroup, ...]:
    """Read every Python file of a directory, except those that start with `_`, by name.

    Each one is a module with a list named `seeds`, and optionally `environments`.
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
                description=description_of(module),
            )
        )
    return tuple(groups)


def select_seeds(
    groups: Iterable[SeedGroup], *, environment: str | None = None, only: Iterable[str] = ()
) -> tuple[SeedGroup, ...]:
    """Return the groups that `seed()` would run. Asking for one of another environment fails."""
    declared: dict[str, SeedGroup] = {}
    for group in groups:
        if group.id in declared:
            raise InvalidSeedError(f"{group.id}: two groups have the same id")
        declared[group.id] = group
    fits = {
        id: not group.environments or environment in group.environments
        for id, group in declared.items()
    }
    wanted = {only} if isinstance(only, str) else set(only)
    if unknown := sorted(wanted - declared.keys()):
        raise InvalidSeedError(f"There is no seed {', '.join(unknown)}")
    if wrong := sorted(id for id in wanted if not fits[id]):
        names = ", ".join(declared[wrong[0]].environments)
        raise InvalidSeedError(f"{wrong[0]}: it is only for the environments {names}")
    return tuple(g for id, g in declared.items() if fits[id] and (not wanted or id in wanted))


async def seed(
    groups: Iterable[SeedGroup],
    *,
    environment: str | None = None,
    only: Iterable[str] = (),
    dry_run: bool = False,
    using: OdeemContext | None = None,
) -> tuple[SeedResult, ...]:
    """Add what is missing, and update what the seeds say must be updated.

    The groups for some environments only run if `environment` is one of them. `only` has the ids
    to run. Every document of every group is validated before writing any.

    With `dry_run` it counts what it would do, without writing or taking the lock. It does run the
    functions that create the documents, and cannot foresee what MongoDB would reject.
    """
    selected = select_seeds(groups, environment=environment, only=only)
    async with outside_transaction(using) as scope:

        async def work() -> tuple[SeedResult, ...]:
            prepared = []
            for group in selected:
                for found in group.seeds:
                    with _noting(group, found):
                        prepared.append((group, found, _prepare(found)))
                        await _check_key(scope, found)
            totals = {group.id: SeedResult(group.id, 0, 0, 0) for group in selected}
            for group, found, items in prepared:
                try:
                    with _noting(group, found):
                        done = await _run(scope, found, items, dry_run)
                except Exception as error:
                    for result in totals.values():
                        if result.inserted or result.updated:
                            error.add_note(
                                Note(
                                    f"Already done in {result.id!r}: {result.inserted} added, "
                                    f"{result.updated} updated"
                                )
                            )
                    raise
                before = totals[group.id]
                totals[group.id] = SeedResult(
                    group.id,
                    before.inserted + done[0],
                    before.updated + done[1],
                    before.unchanged + done[2],
                )
            return tuple(totals.values())

        return await (work() if dry_run else locked(scope, work))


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
    """Fields that the seed writes, without the identity and those that Odeem manages."""


def _prepare(found: Seed[Any]) -> list[_Prepared]:
    """Validate everything before writing anything."""
    model: type[Model] = found.model
    names = found.key
    fields = metadata(model).fields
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
        document = encode(model.model_validate(decode(model, encode(entity))))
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
        written = tuple(
            name
            for name, field in fields.items()
            if name in given and name != "id" and field.managed is None
        )
        prepared[key] = _Prepared(key, entity, document, written)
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
    projection = None if found.update else dict.fromkeys(paths, 1)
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
