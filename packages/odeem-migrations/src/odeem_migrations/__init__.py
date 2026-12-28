"""Resumable data migrations and explicit index creation, on top of Odeem.

A data step declares which documents are still pending. That filter, and not a saved position, is
what makes a step resumable: whoever stopped halfway only has to run it again.
"""

from importlib.metadata import version as _version

from .errors import (
    ChangedMigrationError,
    DuplicateValuesError,
    IndexConflictError,
    InvalidMigrationError,
    MigrationError,
    MigrationLockedError,
    MigrationOrderError,
    StillPendingError,
    UnconfirmedMigrationError,
)
from .indexes import create_indexes
from .runner import (
    AppliedMigration,
    Migration,
    MigrationPlan,
    PendingMigration,
    PendingStep,
    inspect_migrations,
    migrate,
)
from .steps import DropField, DropIndex, Step, Transform, Update

__version__ = _version("odeem-migrations")

__all__ = [
    "__version__",
    "AppliedMigration", "ChangedMigrationError", "DropField", "DropIndex", "DuplicateValuesError",
    "IndexConflictError", "InvalidMigrationError", "Migration", "MigrationError",
    "MigrationLockedError", "MigrationOrderError", "MigrationPlan", "PendingMigration",
    "PendingStep", "Step", "StillPendingError", "Transform", "UnconfirmedMigrationError",
    "Update", "create_indexes", "inspect_migrations", "migrate",
]  # fmt: skip
