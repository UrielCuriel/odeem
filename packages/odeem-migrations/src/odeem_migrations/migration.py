"""Declaration of a migration, and the files that hold them."""

from __future__ import annotations

import inspect
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from bson import encode
from odeem.context import CODEC

from .errors import InvalidMigrationError
from .steps import Step

FILE = re.compile(r"\d+_\w+\.py")
_NAMES = {"requires", "up", "down"}


@dataclass(frozen=True, slots=True, init=False)
class Migration:
    """Steps under a stable `id`. It is applied and reverted on its own.

    `requires` has the ids that must be applied before. `down` has the steps that undo it; without
    it, they are derived if every step knows its inverse.
    """

    id: str
    steps: tuple[Step, ...]
    requires: tuple[str, ...]
    down: tuple[Step, ...] | None
    """`None` if it cannot be reverted."""
    description: str = field(compare=False)

    def __init__(
        self,
        id: str,
        *steps: Step,
        requires: Iterable[str] = (),
        down: Sequence[Step] | None = None,
        description: str = "",
    ) -> None:
        if not id or not steps:
            raise InvalidMigrationError(f"{id or 'A migration'}: it needs an id and a step")
        if isinstance(requires, str):
            raise InvalidMigrationError(f"{id}: `requires` is a list of ids")
        if down is None:
            inverses = [step.inverse() for step in reversed(steps)]
            known = [step for step in inverses if step is not None]
            down = known if len(known) == len(inverses) else None
        if not all(isinstance(step, Step) for step in (*steps, *(down or ()))):
            raise InvalidMigrationError(f"{id}: `up` and `down` are lists of steps")
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "steps", steps)
        object.__setattr__(self, "requires", tuple(requires))
        object.__setattr__(self, "down", tuple(down) if down else None)
        object.__setattr__(self, "description", description)

    @property
    def digest(self) -> str:
        """Hash of the steps. For a function it covers only its name, not its code."""
        steps = {"steps": [step.signature() for step in self.steps]}
        return sha256(encode(steps, codec_options=CODEC)).hexdigest()


def load_migrations(directory: str | Path) -> tuple[Migration, ...]:
    """Read the files named like `0001_add_city.py`. The name of the file is the id.

    Each one is a module with `up`, and optionally `requires` and `down`. Reading them runs their
    code, but performs no IO of its own.
    """
    folder = Path(directory)
    if not folder.is_dir():
        raise InvalidMigrationError(f"There is no directory {str(folder)!r}")
    paths = sorted(path for path in folder.iterdir() if FILE.fullmatch(path.name))
    return sort_migrations(_load(path) for path in paths)


def _load(path: Path) -> Migration:
    spec = spec_from_file_location(f"odeem_migrations_files.{path.stem}", path)
    assert spec is not None and spec.loader is not None
    loaded = module_from_spec(spec)
    try:
        spec.loader.exec_module(loaded)
    except InvalidMigrationError as error:
        raise InvalidMigrationError(f"{path.name}: {error}") from error
    module = vars(loaded)
    if not isinstance(module.get("up"), (list, tuple)):
        raise InvalidMigrationError(f"{path.name}: it needs a list of steps named `up`")
    return Migration(
        path.stem,
        *module["up"],
        requires=module.get("requires", ()),
        down=module.get("down"),
        description=inspect.cleandoc(module.get("__doc__") or "").partition("\n")[0],
    )


def sort_migrations(migrations: Iterable[Migration]) -> tuple[Migration, ...]:
    """Put each migration after those it requires, and otherwise keep the order."""
    declared = tuple(migrations)
    by_id = {migration.id: migration for migration in declared}
    if len(by_id) != len(declared):
        raise InvalidMigrationError("Two migrations have the same id")
    placed: dict[str, Migration] = {}

    def place(migration: Migration, above: tuple[str, ...]) -> None:
        if migration.id in above:
            raise InvalidMigrationError(f"{migration.id}: it requires itself, through others")
        if migration.id not in placed:
            for id in migration.requires:
                if id in by_id:
                    place(by_id[id], (*above, migration.id))
            placed[migration.id] = migration

    for migration in declared:
        place(migration, ())
    return tuple(placed.values())


def required_by(migrations: Mapping[str, Migration], ids: Iterable[str]) -> set[str]:
    """The given ids and everything they require, directly or not."""
    found: set[str] = set()
    waiting = list(ids)
    while waiting:
        id = waiting.pop()
        if id not in found:
            found.add(id)
            waiting += migrations[id].requires if id in migrations else ()
    return found
