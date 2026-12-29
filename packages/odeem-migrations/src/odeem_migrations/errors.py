"""Migration errors. Messages name migrations, collections and fields, never stored values."""

from odeem.errors import OdeemError


class MigrationError(OdeemError):
    """Base class of every error raised by this package."""


class InvalidMigrationError(MigrationError):
    """A migration is declared in a way that cannot run."""


class ChangedMigrationError(MigrationError):
    """A migration was edited after it finished in this database."""


class MigrationOrderError(MigrationError):
    """A migration depends on another one in a way that prevents running or reverting it."""


class UnconfirmedMigrationError(MigrationError):
    """A pending migration removes something and nobody confirmed it."""


class IrreversibleMigrationError(MigrationError):
    """A migration cannot be reverted because it does not say how."""


class MigrationLockedError(MigrationError):
    """Another process is migrating this database, or took the lock over."""


class StillPendingError(MigrationError):
    """A step leaves documents pending, so it could never be considered finished."""


class IndexConflictError(MigrationError):
    """An existing index prevents creating the declared one."""


class DuplicateValuesError(MigrationError):
    """A unique index cannot be created because documents repeat its value."""
