"""Reads the Python files of migrations and seeds."""

from __future__ import annotations

import inspect
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .errors import MigrationError, explain


def load_module(path: Path) -> dict[str, Any]:
    """Run a file and return its names. An error in a declaration says which file has it."""
    spec = spec_from_file_location(f"odeem_migrations_files.{path.parent.name}.{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except MigrationError as error:
        raise type(error)(f"{path.name}: {error}") from error
    except ValidationError as error:
        raise MigrationError(f"{path.name}: {explain(error)}") from None
    return vars(module)


def description_of(module: dict[str, Any]) -> str:
    """First line of the docstring."""
    return inspect.cleandoc(module.get("__doc__") or "").partition("\n")[0]
