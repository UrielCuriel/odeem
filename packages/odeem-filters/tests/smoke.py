"""Comprueba un paquete ya instalado, sin dependencias de desarrollo ni MongoDB.

uv run --isolated --no-project --with dist/*.whl packages/odeem-filters/tests/smoke.py 0.1.0a1
"""

import sys
from importlib.metadata import metadata
from importlib.resources import files

from odeem import Attr, Model
from odeem_filters import PagedFilters, filter_by, sort_by
from pydantic import ValidationError


class Item(Model, collection="items"):
    id: Attr[str]
    count: Attr[int]


class ItemFilters(PagedFilters[Item]):
    count = filter_by(Item.count.gte)
    sort = sort_by(Item.count.desc())


info = metadata("odeem-filters")
assert info["Version"] == sys.argv[1], info["Version"]
assert info["License-Expression"] == "Apache-2.0" and info["License-File"] == "LICENSE"
assert "site-packages" in str(files("odeem_filters")), "se importó el código fuente"
assert files("odeem_filters").joinpath("py.typed").is_file()

command = ItemFilters.model_validate({"where": {"count": {"gte": 5}}}).apply(Item.find()).compile()
assert (command.filter, command.sort) == ({"count": {"$gte": 5}}, (("count", -1),))
try:
    ItemFilters.model_validate({"where": {"id": {"eq": "a"}}})
except ValidationError:
    print("ok", info["Version"])
else:
    raise AssertionError("se aceptó un campo sin declarar")
