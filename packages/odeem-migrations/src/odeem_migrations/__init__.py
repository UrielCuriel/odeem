"""Data migrations that can stop, continue and be reverted, on top of Odeem.

Each migration is a file that is applied on its own. A step declares what is still pending, and
that, not a saved position, is what makes it resumable. The `odeem-migrations` command runs them.

Seeds are apart: they add data that must exist, with the current models, and can be repeated.
"""

from importlib.metadata import version as _version

from .check import CollectionCheck, check_documents
from .drafts import draft_migrations, new_migration, new_seed
from .environment import get_environment, set_environment
from .errors import (
    ChangedMigrationError,
    ChangedSeedError,
    DuplicateValuesError,
    EnvironmentMismatchError,
    IndexConflictError,
    InvalidMigrationError,
    InvalidSeedError,
    IrreversibleMigrationError,
    MigrationError,
    MigrationLockedError,
    MigrationOrderError,
    SeedWriteError,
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
from .seeds import Seed, SeedGroup, SeedResult, load_seeds, seed
from .steps import TODO, AddField, DropField, DropIndex, Rename, Run, Step, Transform, Update

__version__ = _version("odeem-migrations")

__all__ = [
    "TODO", "__version__",
    "AddField", "ChangedMigrationError", "ChangedSeedError", "CollectionCheck", "DropField",
    "DropIndex", "DuplicateValuesError", "EnvironmentMismatchError", "IndexConflictError",
    "InvalidMigrationError", "InvalidSeedError", "IrreversibleMigrationError", "Migration",
    "MigrationError", "MigrationLockedError", "MigrationOrderError", "MigrationPlan",
    "MigrationResult", "MigrationStatus", "Rename", "Run", "Seed", "SeedGroup", "SeedResult",
    "SeedWriteError", "Step", "StillPendingError", "Transform", "UnconfirmedMigrationError",
    "Update",
    "check_documents", "create_indexes", "draft_migrations", "get_environment",
    "inspect_migrations", "load_migrations", "load_seeds", "migrate", "new_migration", "new_seed",
    "revert", "seed", "set_environment",
]  # fmt: skip
