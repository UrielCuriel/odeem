"""The `odeem-migrations` command."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tomllib
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from odeem import Model, OdeemContext
from odeem.errors import OdeemError
from pydantic import ValidationError
from pymongo import AsyncMongoClient
from pymongo.errors import ConfigurationError, OperationFailure, PyMongoError

from .check import check_documents
from .drafts import draft_migrations, new_migration, new_seed
from .environment import get_environment, set_environment
from .errors import InvalidMigrationError, Note, explain
from .indexes import create_indexes
from .migration import Migration, load_migrations, required_by
from .models import import_models, without_kinds
from .runner import MigrationResult, inspect_migrations, migrate, revert
from .seeds import SeedGroup, load_seeds, seed

_SETTINGS = {"directory", "seeds", "database", "url-env", "models"}


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the command and return its exit code."""
    options = _parser().parse_args(arguments)
    # The project is not always installed, and its models have to be imported.
    sys.path.insert(0, os.getcwd())
    try:
        return asyncio.run(_run(options, _settings()))
    except Exception as error:
        print(f"error: {_describe(error)}", file=sys.stderr)
        for note in getattr(error, "__notes__", ()):
            if isinstance(note, Note):
                print(f"  {note}", file=sys.stderr)
        return 1


def _describe(error: Exception) -> str:
    """The message of an error, unless it may have stored values.

    Those of the server may, and so may those of the project's own code, such as `int("...")` in a
    `Transform`. Of these it says where they were raised.
    """
    if isinstance(error, ValidationError):
        return explain(error)
    if not isinstance(error, OperationFailure):
        if isinstance(error, (OdeemError, PyMongoError, OSError, ImportError)):
            return str(error)
        frame = traceback.extract_tb(error.__traceback__)[-1]
        return f"{type(error).__name__} in {frame.filename}:{frame.lineno}, {frame.name}"
    details = error.details or {}
    rejected = details.get("writeErrors", ())
    codes = sorted({str(e.get("code")) for e in rejected}) or [str(error.code)]
    name = details.get("codeName")
    return f"MongoDB refused it: {type(error).__name__}, code {', '.join(codes)}" + (
        f" ({name})" if name else ""
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="odeem-migrations",
        description="Data migrations and seeds for MongoDB. Settings: [tool.odeem-migrations] in "
        "pyproject.toml, with directory, seeds, database, url-env and models.",
    )
    parser.add_argument("--directory", help="where the migrations are (default: migrations)")
    parser.add_argument("--seeds", help="where the seeds are (default: seeds)")
    # Not the URL itself: other users of the machine can see the arguments of a command.
    parser.add_argument("--url-env", help="variable with the MongoDB URL (default: MONGODB_URL)")
    parser.add_argument("--database", help="default: the one in the settings or in the URL")
    commands = parser.add_subparsers(dest="command", required=True)

    new = commands.add_parser("new", help="create a migration, or a seed")
    new.add_argument("name")
    kind = new.add_mutually_exclusive_group()
    kind.add_argument("--seed", action="store_true", help="create a seed instead")
    kind.add_argument("--from-models", action="store_true", help="draft what the models changed")

    status = commands.add_parser("status", help="show what is applied and what is pending")
    status.add_argument("--count", action="store_true", help="count the pending documents")

    up = commands.add_parser("up", help="apply everything, or only some and what they require")
    up.add_argument("ids", nargs="*", metavar="id")
    up.add_argument("--dry-run", action="store_true", help="count what each step has pending now")
    down = commands.add_parser("down", help="revert one migration")
    down.add_argument("id")
    for command in (up, down):
        command.add_argument(
            "--confirm", action="append", default=[], metavar="ID", help="it may remove data"
        )
    sow = commands.add_parser("seed", help="add the data that must exist")
    sow.add_argument("ids", nargs="*", metavar="id")
    sow.add_argument("--env", help="fail unless the database is recorded as this environment")
    sow.add_argument("--dry-run", action="store_true", help="count what it would do")
    for command in (up, down, sow):
        command.add_argument(
            "--accept-edit", action="append", default=[], metavar="ID",
            help="it was edited after it started, and what it did is still right",
        )  # fmt: skip

    where = commands.add_parser("environment", help="show or record which one the database is")
    where.add_argument("name", nargs="?")
    where.add_argument("--replace", metavar="OLD", help="change it, if it is still this one")

    check = commands.add_parser("check", help="find documents that the models cannot read")
    check.add_argument("--sample", type=int, help="read only this many of each collection")
    indexes = commands.add_parser("indexes", help="compare the declared indexes")
    indexes.add_argument("--create", action="store_true", help="create the missing ones")
    return parser


def _settings() -> dict[str, Any]:
    path = Path("pyproject.toml")
    if not path.exists():
        return {}
    settings = tomllib.loads(path.read_text()).get("tool", {}).get("odeem-migrations", {})
    if unknown := sorted(settings.keys() - _SETTINGS):
        raise InvalidMigrationError(f"[tool.odeem-migrations] does not have {', '.join(unknown)}")
    found: dict[str, Any] = settings
    return found


async def _run(options: argparse.Namespace, settings: dict[str, Any]) -> int:
    directory = Path(options.directory or settings.get("directory", "migrations"))
    seeds = Path(options.seeds or settings.get("seeds", "seeds"))
    if options.command == "new":
        return _new(options, directory, seeds, settings)

    variable = options.url_env or settings.get("url-env", "MONGODB_URL")
    url = os.environ.get(variable)
    if not url:
        raise InvalidMigrationError(f"Set the variable {variable} to the MongoDB URL")
    # Read before connecting, so that a mistake in a file shows at once.
    models = _models(settings) if options.command in ("check", "indexes") else ()
    groups = load_seeds(seeds) if options.command == "seed" else ()
    uses_migrations = options.command in ("status", "up", "down")
    migrations = load_migrations(directory) if uses_migrations else ()
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(url)
    async with client:
        name = options.database or settings.get("database")
        try:
            database = client[name] if name else client.get_default_database()
        except ConfigurationError:
            raise InvalidMigrationError("Pass --database, or put it in the settings") from None
        async with OdeemContext(database):
            match options.command:
                case "status":
                    return await _status(migrations, count=options.count)
                case "up":
                    return await _up(migrations, options)
                case "down":
                    result = await revert(
                        migrations,
                        options.id,
                        confirm=options.confirm,
                        accept_edits=options.accept_edit,
                    )
                    _show("reverted", result)
                    return 0
                case "environment":
                    return await _environment(options.name, options.replace)
                case "seed":
                    return await _seed(groups, options)
                case "check":
                    return await _check(models, options.sample)
                case _:
                    return await _indexes(models, options.create)


def _models(settings: dict[str, Any]) -> tuple[type[Model], ...]:
    if not isinstance(modules := settings.get("models"), list):
        raise InvalidMigrationError(
            'Say where the models are: models = ["shop.models"] in [tool.odeem-migrations]'
        )
    return import_models(modules)


def _new(
    options: argparse.Namespace, directory: Path, seeds: Path, settings: dict[str, Any]
) -> int:
    if options.seed:
        created: tuple[Path, ...] = (new_seed(seeds, options.name),)
    elif options.from_models:
        created = draft_migrations(directory, options.name, _models(settings))
        if not created:
            print(f"Nothing to migrate. {directory / 'models.json'} is up to date.")
    else:
        created = (new_migration(directory, options.name),)
    for path in created:
        print(f"created   {path}")
    if options.from_models and created:
        print(f"updated   {directory / 'models.json'}  restore it too if you discard the draft")
    return 0


async def _status(migrations: Sequence[Migration], *, count: bool) -> int:
    plan = await inspect_migrations(migrations, count=count)
    for status in plan.migrations:
        extra = f"  {status.finished_at:%Y-%m-%d %H:%M}" if status.finished_at else ""
        if status.counts is not None:
            extra = f"  {sum(status.counts)} left"
        extra += "  edited after it started" if status.edited else ""
        print(f"{status.state:9} {status.migration.id}{extra}")
    for id in plan.unknown:
        print(f"{'unknown':9} {id}  applied here, but not in the code")
    return 0


async def _up(migrations: Sequence[Migration], options: argparse.Namespace) -> int:
    only = options.ids or None
    if options.dry_run:
        by_id = {migration.id: migration for migration in migrations}
        if missing := sorted(set(only or ()) - by_id.keys()):
            raise InvalidMigrationError(f"There is no migration {', '.join(missing)}")
        selected = required_by(by_id, only or by_id)
        plan = await inspect_migrations(migrations, count=True)
        for status in plan.pending:
            if status.migration.id in selected and status.counts is not None:
                print(f"{status.state:9} {status.migration.id}")
                for step, left in zip(status.migration.steps, status.counts, strict=False):
                    print(f"  {left:>9} {step}{'  needs --confirm' if step.destructive else ''}")
        return 0
    results = await migrate(
        migrations, only=only, confirm=options.confirm, accept_edits=options.accept_edit
    )
    for result in results:
        _show("applied", result)
    if not results:
        print("Nothing to apply.")
    return 0


def _show(action: str, result: MigrationResult) -> None:
    print(f"{action:9} {result.id}  {sum(result.changed)} changed")
    if result.left is None:
        print("            what is pending now could not be counted; see `status --count`")
    elif left := sum(result.left):
        print(f"  {left:>9} pending again: written meanwhile in the old form, or by a later step")


async def _environment(name: str | None, replace: str | None) -> int:
    if name is not None:
        await set_environment(name, replace=replace)
    elif replace is not None:
        raise InvalidMigrationError("Give the new name too: environment NEW --replace OLD")
    print(await get_environment() or "This database has no environment recorded.")
    return 0


async def _seed(groups: Sequence[SeedGroup], options: argparse.Namespace) -> int:
    environments = {group.id: ", ".join(group.environments) for group in groups}
    results = await seed(
        groups,
        environment=options.env,
        only=options.ids,
        accept_edits=options.accept_edit,
        dry_run=options.dry_run,
    )
    for result in results:
        if result.skipped == "environment":
            print(f"skipped   {result.id}  only for {environments[result.id]}")
        elif result.skipped:
            print(f"skipped   {result.id}  it runs once, and it already did")
        else:
            print(
                f"{'would run' if options.dry_run else 'seeded':9} {result.id}  "
                f"{result.inserted} added, {result.updated} updated, {result.unchanged} unchanged"
            )
    return 0


async def _check(models: Sequence[type[Model]], sample: int | None) -> int:
    failed = False
    for found in await check_documents(models, sample=sample):
        failed = failed or found.unreadable > 0
        print(f"{found.collection}: {found.unreadable} of {found.documents} cannot be read")
        for (path, kind), number in sorted(found.problems.items()):
            print(f"  {number:>9} {path}: {kind}")
        for path, number in sorted(found.unknown.items()):
            print(f"  {number:>9} {path}: not in the model")
    return int(failed)


async def _indexes(models: Sequence[type[Model]], create: bool) -> int:
    satisfied = True
    for model in without_kinds(models):
        plan = await model.inspect_indexes()
        if create:
            for name in await create_indexes(plan):
                print(f"created   {plan.collection}.{name}")
            continue
        satisfied = satisfied and plan.satisfied
        for check in plan.checks:
            name = check.declared.name if check.declared else (check.stored or {})["name"]
            print(f"{check.state:10} {plan.collection}.{name}")
    return int(not satisfied)
