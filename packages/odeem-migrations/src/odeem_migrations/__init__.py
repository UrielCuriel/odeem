"""Data migrations that can stop, continue and be reverted, on top of Odeem.

Each migration is a file that is applied on its own. A step declares what is still pending, and
that, not a saved position, is what makes it resumable. The `odeem-migrations` command runs them.
"""

from importlib.metadata import version as _version

from .check import CollectionCheck, check_documents
from .drafts import draft_migrations, new_migration
from .errors import (
    ChangedMigrationError,
    DuplicateValuesError,
    IndexConflictError,
    InvalidMigrationError,
    IrreversibleMigrationError,
    MigrationError,
    MigrationLockedError,
    MigrationOrderError,
    StillPendingError,
    UnconfirmedMigrationError,
)
from .indexes import create_indexes
from .migration import Migration, load_migrations
from .runner import (
    MigrationPlan,
    MigrationResult,
    MigrationStatus,
    inspect_migrations,
    migrate,
    revert,
)
from .steps import TODO, AddField, DropField, DropIndex, Rename, Run, Step, Transform, Update

__version__ = _version("odeem-migrations")

__all__ = [
    "TODO", "__version__",
    "AddField", "ChangedMigrationError", "CollectionCheck", "DropField", "DropIndex",
    "DuplicateValuesError", "IndexConflictError", "InvalidMigrationError",
    "IrreversibleMigrationError", "Migration", "MigrationError", "MigrationLockedError",
    "MigrationOrderError", "MigrationPlan", "MigrationResult", "MigrationStatus", "Rename", "Run",
    "Step", "StillPendingError", "Transform", "UnconfirmedMigrationError", "Update",
    "check_documents", "create_indexes", "draft_migrations", "inspect_migrations",
    "load_migrations", "migrate", "new_migration", "revert",
]  # fmt: skip
