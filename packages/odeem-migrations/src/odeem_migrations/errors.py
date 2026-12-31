"""Migration errors. Messages name migrations, collections and fields, never stored values."""

from collections.abc import Container, Iterable

from odeem.errors import OdeemError
from pydantic import ValidationError


class MigrationError(OdeemError):
    """Base class of every error raised by this package."""


class InvalidMigrationError(MigrationError):
    """A migration is declared in a way that cannot run."""


class InvalidSeedError(MigrationError):
    """A seed is declared in a way that cannot run, or that would not be repeatable."""


class ChangedSeedError(MigrationError):
    """A seed that runs once was edited after it started in this database."""


class EnvironmentMismatchError(MigrationError):
    """The database is not of the environment that was asked for, or it is not known."""


class ChangedMigrationError(MigrationError):
    """A migration was edited after it started in this database."""


class MigrationOrderError(MigrationError):
    """A migration depends on another one in a way that prevents running or reverting it."""


class UnconfirmedMigrationError(MigrationError):
    """A migration removes something, or could, and nobody confirmed it."""


class IrreversibleMigrationError(MigrationError):
    """A migration cannot be reverted because it does not say how."""


class MigrationLockedError(MigrationError):
    """Another process is migrating this database, or took the lock over."""


class StillPendingError(MigrationError):
    """A step leaves documents pending, so it could never be considered finished."""


class IndexConflictError(MigrationError):
    """An existing index prevents creating the declared one."""


class SeedWriteError(MigrationError):
    """MongoDB rejected some documents of a seed. The others were added."""


class DuplicateValuesError(MigrationError):
    """Documents repeat the value of a unique index, so it or they cannot be added."""


class Note(str):
    """A note of this package, which has no values. The ones of other code may have them."""

    __slots__ = ()


def safe_path(location: Iterable[int | str], names: Container[int | str]) -> str:
    """Path of an error with `*` for whatever is not the name of a field, such as a key."""
    return ".".join(str(part) if part in names else "*" for part in location) or "(model)"


def explain(error: ValidationError, names: Container[int | str] | None = None) -> str:
    """Say where a model rejects a value and why. The message of Pydantic has the value.

    Without the `names` of its fields, only the first part of each path is known to be one.
    """
    found = []
    for each in error.errors(include_input=False, include_context=False, include_url=False):
        location, kind = each["loc"], each["type"]
        if names is None:
            first = () if kind == "extra_forbidden" else location[:1]
            path = safe_path(first, first) + ".*" * (len(location) - len(first))
        else:
            path = safe_path(location, names)
        found.append(f"{path}: {kind}")
    return f"{error.title}: {', '.join(found)}"
