"""Comprueba un paquete ya instalado, sin dependencias de desarrollo ni MongoDB.

uv run --isolated --no-project --with dist/*.whl packages/odeem-migrations/tests/smoke.py 0.1.0a1
"""

import sys
from importlib.metadata import metadata
from importlib.resources import files

from odeem_migrations import DropField, InvalidMigrationError, Migration, Update

info = metadata("odeem-migrations")
assert info["Version"] == sys.argv[1], info["Version"]
assert info["License-Expression"] == "Apache-2.0" and info["License-File"] == "LICENSE"
assert "site-packages" in str(files("odeem_migrations")), "se importó el código fuente"
assert files("odeem_migrations").joinpath("py.typed").is_file()

assert Migration("0001", DropField("items", "old")).destructive
try:
    Update("items", pending={}, set={"count": 0})
except InvalidMigrationError:
    print("ok", info["Version"])
else:
    raise AssertionError("se aceptó un paso sin `pending`")
