"""The `odeem-migrations` command."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from odeem import Model, OdeemContext
from odeem.errors import OdeemError
from pymongo import AsyncMongoClient
from pymongo.errors import ConfigurationError, PyMongoError

from .check import check_documents
from .drafts import draft_migrations, new_migration
from .errors import InvalidMigrationError
from .indexes import create_indexes
from .migration import Migration, load_migrations, required_by
from .models import import_models
from .runner import MigrationResult, inspect_migrations, migrate, revert

_SETTINGS = {"directory", "database", "url-env", "models"}


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the command and return its exit code."""
    options = _parser().parse_args(arguments)
    # The project is not always installed, and its models have to be imported.
    sys.path.insert(0, os.getcwd())
    try:
        return asyncio.run(_run(options, _settings()))
    except (OdeemError, PyMongoError, OSError, ImportError) as error:
        print(f"error: {error}", file=sys.stderr)
        for note in getattr(error, "__notes__", ()):
            print(f"  {note}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="odeem-migrations",
        description="Data migrations for MongoDB. Settings: [tool.odeem-migrations] in "
        "pyproject.toml, with directory, database, url-env and models.",
    )
    parser.add_argument("--directory", help="where the migrations are (default: migrations)")
    parser.add_argument("--url", help="MongoDB URL (default: the variable MONGODB_URL)")
    parser.add_argument("--database", help="default: the one in the settings or in the URL")
    commands = parser.add_subparsers(dest="command", required=True)

    new = commands.add_parser("new", help="create a migration")
    new.add_argument("name")
    new.add_argument("--from-models", action="store_true", help="draft what the models changed")

    status = commands.add_parser("status", help="show what is applied and what is pending")
    status.add_argument("--count", action="store_true", help="count the pending documents")

    up = commands.add_parser("up", help="apply everything, or only some and what they require")
    up.add_argument("ids", nargs="*", metavar="id")
    up.add_argument("--dry-run", action="store_true", help="show what would run, and count it")
    down = commands.add_parser("down", help="revert one migration")
    down.add_argument("id")
    for command in (up, down):
        command.add_argument(
            "--confirm", action="append", default=[], metavar="ID", help="it may remove data"
        )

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
    if options.command == "new":
        return _new(options, directory, settings)

    variable = settings.get("url-env", "MONGODB_URL")
    url = options.url or os.environ.get(variable)
    if not url:
        raise InvalidMigrationError(f"Set the variable {variable}, or pass --url")
    # Read before connecting, so that a mistake in a file shows at once.
    models = _models(settings) if options.command in ("check", "indexes") else ()
    migrations = () if models else load_migrations(directory)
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
                    result = await revert(migrations, options.id, confirm=options.confirm)
                    _show("reverted", result)
                    return 0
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


def _new(options: argparse.Namespace, directory: Path, settings: dict[str, Any]) -> int:
    if options.from_models:
        created = draft_migrations(directory, options.name, _models(settings))
        if not created:
            print(f"Nothing to migrate. {directory / 'models.json'} is up to date.")
    else:
        created = (new_migration(directory, options.name),)
    for path in created:
        print(f"created   {path}")
    return 0


async def _status(migrations: Sequence[Migration], *, count: bool) -> int:
    plan = await inspect_migrations(migrations, count=count)
    for status in plan.migrations:
        extra = f"  {status.finished_at:%Y-%m-%d %H:%M}" if status.finished_at else ""
        if status.counts is not None:
            extra = f"  {sum(status.counts)} left"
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
                    print(f"  {left:>9} {step}{'  removes data' if step.destructive else ''}")
        return 0
    results = await migrate(migrations, only=only, confirm=options.confirm)
    for result in results:
        _show("applied", result)
    if not results:
        print("Nothing to apply.")
    return 0


def _show(action: str, result: MigrationResult) -> None:
    print(f"{action:9} {result.id}  {sum(result.changed)} changed")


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
    for model in models:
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
