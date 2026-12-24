"""Comprueba un paquete ya instalado, sin dependencias de desarrollo ni MongoDB.

uv run --isolated --no-project --with dist/*.whl packages/odeem/tests/smoke.py 0.1.0a1
"""

import asyncio
import sys
from importlib.metadata import metadata as distribution
from importlib.metadata import requires
from importlib.resources import files

import odeem
from odeem import Attr, Contract, Model
from odeem.errors import NoActiveContextError


class Item(Model, collection="items"):
    id: Attr[str]
    name: Attr[str]


class ItemName(Contract[Item]):
    name: str


info = distribution("odeem")
assert odeem.__version__ == info["Version"] == sys.argv[1], odeem.__version__
assert info["License-Expression"] == "Apache-2.0" and info["License-File"] == "LICENSE"
assert "site-packages" in str(files("odeem")), "se importó el código fuente, no el paquete"
assert files("odeem").joinpath("py.typed").is_file()
assert {r.split(">")[0] for r in requires("odeem") or []} == {
    "annotated-types",
    "pydantic",
    "pymongo",
}

query = Item.find().where(Item.name.eq("a")).select(ItemName)
assert query.compile().filter == {"name": {"$eq": "a"}}
try:
    asyncio.run(query.to_list())
except NoActiveContextError:
    print("ok", odeem.__version__)
else:
    raise AssertionError("se ejecutó sin contexto")
