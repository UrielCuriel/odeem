"""Checks an installed package, without development dependencies or MongoDB.

uv run --isolated --no-project --with dist/*.whl packages/odeem-migrations/tests/smoke.py 0.1.0a1
"""

import subprocess
import sys
from importlib.metadata import metadata
from importlib.resources import files
from pathlib import Path

from odeem_migrations import AddField, DropField, InvalidMigrationError, Migration, Update

info = metadata("odeem-migrations")
assert info["Version"] == sys.argv[1], info["Version"]
assert info["License-Expression"] == "Apache-2.0" and info["License-File"] == "LICENSE"
assert "site-packages" in str(files("odeem_migrations")), "the source code was imported"
assert files("odeem_migrations").joinpath("py.typed").is_file()

assert Migration("0001", AddField("items", "new", 0)).down == (DropField("items", "new"),)
command = Path(sys.executable).with_name("odeem-migrations")
assert "check" in subprocess.run([command, "--help"], capture_output=True, text=True).stdout
try:
    Update("items", pending={}, set={"count": 0})
except InvalidMigrationError:
    print("ok", info["Version"])
else:
    raise AssertionError("a step without `pending` was accepted")
