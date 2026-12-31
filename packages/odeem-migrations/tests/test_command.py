"""Files, drafts, checking documents and the command, from start to finish."""

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from enum import Enum
from pathlib import Path
from typing import Any

import pytest
from odeem import Attr, Embedded, Index, Model, OdeemContext, default
from odeem_migrations import (
    InvalidMigrationError,
    check_documents,
    draft_migrations,
    load_migrations,
    migrate,
    new_migration,
    revert,
)
from odeem_migrations.cli import main
from pydantic import Field


def test_new_file_loads_once_it_has_steps(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    first = new_migration(folder, 'Café "stock"')
    assert first.name == "0001_café_stock.py"
    with pytest.raises(InvalidMigrationError, match="a step"):
        load_migrations(folder)
    first.write_text(first.read_text().replace("up = []", 'up = [AddField("p", "stock", 0)]'))
    second = new_migration(folder, "rename")
    second.write_text(
        'from odeem_migrations import Rename\nrequires = ["0003_x"]\nup = [Rename("p", "a", "b")]'
    )
    (folder / "0003_x.py").write_text(first.read_text())
    (folder / "helpers.py").write_text("raise RuntimeError")
    loaded = load_migrations(folder)
    assert [m.id for m in loaded] == ["0001_café_stock", "0003_x", "0002_rename"]
    assert loaded[0].description == "Café stock." and loaded[0].down is not None
    assert new_migration(folder, "next").name == "0004_next.py"
    with pytest.raises(InvalidMigrationError, match="no directory"):
        load_migrations(tmp_path / "missing")


@pytest.mark.parametrize(
    "page", ["docs/guide/migrations.md", "packages/odeem-migrations/README.md"]
)
async def test_documented_file(db: OdeemContext, tmp_path: Path, page: str) -> None:
    """The example file loads, applies and reverts without losing precision."""
    text = (Path(__file__).parents[3] / page).read_text()
    code = next(b for b in re.findall(r"```py(?:thon)?\n(.*?)```", text, re.S) if "up = [" in b)
    (tmp_path / "0001_price_in_cents.py").write_text(code)
    before = [{"_id": 1, "price": 19.99}, {"_id": 2, "price": 5.0}]
    await db.database["products"].insert_many(before)
    migrations = load_migrations(tmp_path)
    await migrate(migrations, using=db)
    products = db.database["products"].find
    assert [p["price"] for p in await products().to_list()] == [1999, 500]
    await revert(migrations, "0001_price_in_cents", using=db)
    assert await products().to_list() == before


class Line(Embedded):
    sku: Attr[str]
    qty: Attr[int]


class OldLine(Embedded):
    sku: Attr[str]


class Color(Enum):
    RED = "red"
    BLUE = "blue"


class OldAddress(Embedded):
    city: Attr[str]


class Address(Embedded):
    city: Attr[str]
    country: Attr[str]


class OldOrder(Model, collection="orders"):
    id: Attr[int]
    client: Attr[str]
    total: Attr[float]
    color: Attr[str]
    note: Attr[str]
    address: Attr[OldAddress]
    lines: Attr[list[OldLine]]

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        return (Index(cls.client.asc()),)


class Order(Model, collection="orders"):
    id: Attr[int]
    customer: Attr[str]
    total: Attr[int]
    color: Attr[Color]
    note: Attr[str | None]
    address: Attr[Address]
    lines: Attr[list[Line]]
    urgent: Attr[bool] = default(False)

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        return (Index(cls.customer.asc()),)


def test_draft_from_models(tmp_path: Path) -> None:
    assert draft_migrations(tmp_path, "start", [OldOrder]) == ()
    assert draft_migrations(tmp_path, "same", [OldOrder]) == ()
    expand, cleanup = draft_migrations(tmp_path, "new order", [Order])
    assert (
        expand.read_text()
        == '''\
"""New order."""

from odeem_migrations import AddField, TODO, Transform, Update

# If 'client' is now 'customer', use Rename('orders', 'client', 'customer') instead of adding one \
and removing the other.
# 'color' was str and is enum('blue', 'red').
# 'total' was float and is int.
requires = []

up = [
    AddField('orders', 'address.country', TODO),
    AddField('orders', 'customer', TODO),
    Transform('orders', pending=TODO, fields=['lines'], apply=TODO),  # lines.*.qty
    Transform('orders', pending=TODO, fields=['color'], apply=TODO),  # color
    Update('orders', pending={'total': {'$type': 'double'}}, set={'total': TODO}),
]
'''
    )
    assert cleanup.name == "0002_new_order_cleanup.py"
    assert """requires = ["0001_new_order"]

up = [
    DropField('orders', 'client'),
    DropIndex('orders', 'client_1', [('client', 1)]),
]""" in cleanup.read_text()
    with pytest.raises(InvalidMigrationError, match="0001_new_order.py: .*TODO"):
        load_migrations(tmp_path)
    assert draft_migrations(tmp_path, "again", [Order]) == ()


async def test_check_documents(db: OdeemContext) -> None:
    good = {"customer": "a", "total": 1, "color": "red", "note": None}
    good |= {"address": {"city": "x", "country": "y"}, "lines": [{"sku": "s", "qty": 1}]}
    await db.database["orders"].insert_many(
        [
            {"_id": 1, **good, "old": "secret"},
            {"_id": 2, **good, "color": "secret", "lines": [{"sku": "s"}, {"sku": "t"}]},
            {"_id": 3, **good, "address": {"city": "x"}},
        ]
    )
    [found] = await check_documents([Order], using=db)
    assert (found.collection, found.documents, found.unreadable) == ("orders", 3, 2)
    assert dict(found.problems) == {
        ("color", "enum"): 1,
        ("lines.*.qty", "missing"): 1,
        ("address.country", "missing"): 1,
    }
    assert dict(found.unknown) == {"old": 1} and "secret" not in repr(found)
    [sampled] = await check_documents([Order], sample=1, using=db)
    assert sampled.documents == 1


MODELS = """
from collections.abc import Iterable
from odeem import Attr, Index, Model

class Product(Model, collection="products"):
    id: Attr[int]
    name: Attr[str]
    {fields}

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        return (Index(cls.name.asc()),)
"""


async def test_command(db: OdeemContext, tmp_path: Path) -> None:
    """The complete walkthrough, in another process and without touching the project using it."""
    (tmp_path / "pyproject.toml").write_text(
        f'[tool.odeem-migrations]\ndatabase = "{db.database.name}"\nmodels = ["shop"]\n'
    )
    environment = os.environ | {"MONGODB_URL": os.environ["ODEEM_MONGO_RS"]}
    environment["PYTHONDONTWRITEBYTECODE"] = "1"

    def run(*arguments: str, code: int = 0) -> str:
        done = subprocess.run(
            [sys.executable, "-m", "odeem_migrations", *arguments],
            cwd=tmp_path, env=environment, capture_output=True, text=True,
        )  # fmt: skip
        assert done.returncode == code, done.stderr
        return done.stdout + done.stderr

    models = tmp_path / "shop.py"
    products = db.database["products"]
    await products.insert_many([{"_id": i, "name": "n", "old": 1} for i in range(3)])
    models.write_text(MODELS.format(fields="old: Attr[int]"))
    assert "up to date" in run("new", "start", "--from-models")
    models.write_text(MODELS.format(fields="stock: Attr[int]"))
    assert "3 of 3 cannot be read" in run("check", code=1)

    assert run("new", "stock", "--from-models").count("created") == 2
    assert "TODO" in run("up", code=1)
    # The description of the models moved on, although nothing is applied.
    assert "up to date" in run("new", "again", "--from-models")
    draft = tmp_path / "migrations" / "0001_stock.py"
    draft.write_text(draft.read_text().replace(", TODO)", ", 5)"))

    assert "        3 AddField('products')" in run("up", "0001_stock", "--dry-run")
    assert "0001_stock  3 changed" in run("up", "0001_stock")
    assert "pending   0002_stock_cleanup  3 left" in run("status", "--count")
    assert "        3 DropField('products')  needs --confirm" in run("up", "--dry-run")
    assert "Confirm it by its id" in run("up", code=1)
    assert "applied" in run("up", "--confirm", "0002_stock_cleanup")
    assert await products.find_one({"_id": 1}) == {"_id": 1, "name": "n", "stock": 5}
    assert "Nothing to apply" in run("up")
    assert "0 of 3" in run("check")
    assert "missing" in run("indexes", code=1)
    assert "created   products.name_1" in run("indexes", "--create")
    assert "equivalent" in run("indexes")
    assert "revert first 0002" in run("down", "0001_stock", "--confirm", "0001_stock", code=1)
    bad = tmp_path / "migrations" / "0003_bad.py"
    bad.write_text(
        "from odeem_migrations import Update\n"
        'up = [Update("products", {"n": None}, {"n": {"$toInt": "$name"}})]\n'
    )
    await products.update_one({"_id": 1}, {"$set": {"name": "secret"}})
    out = run("up", "0003_bad", code=1)
    assert "MongoDB refused it: OperationFailure, code 241 (ConversionFailure)" in out
    assert "In migration '0003_bad', step 1" in out and "secret" not in out
    bad.write_text(
        "from odeem_migrations import Transform\n"
        "def apply(document):\n"
        "    try:\n"
        "        return {'n': int(document['name'])}\n"
        "    except ValueError as error:\n"
        "        error.add_note(document['name'])\n"
        "        raise\n"
        'up = [Transform("products", {"_id": 1, "n": None}, ["name", "n"], apply)]\n'
    )
    out = run("up", "0003_bad", "--accept-edit", "0003_bad", code=1)
    assert "error: ValueError in " in out and "0003_bad.py:4, apply" in out
    assert "In migration '0003_bad', step 1" in out and "secret" not in out
    assert "no `down`" in run("down", "0002_stock_cleanup", code=1)


@pytest.mark.parametrize(
    ("settings", "arguments", "message"),
    [
        ("", ["status"], "Set the variable MONGODB_URL"),
        ("", ["check", "--sample", "1"], "Set the variable"),
        ("url = 1", ["status"], "does not have url"),
        ('url-env = "X"', ["status"], "Set the variable X"),
        ("", ["new", "a", "--from-models"], "Say where the models are"),
    ],
)
def test_command_mistakes(
    settings: str,
    arguments: list[str],
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [*sys.path])
    monkeypatch.delenv("MONGODB_URL", raising=False)
    Path("pyproject.toml").write_text(f"[tool.odeem-migrations]\n{settings}\n")
    assert main(arguments) == 1
    assert message in capsys.readouterr().err


class Settings(Model, collection="settings"):
    id: Attr[int]
    limits: Attr[dict[str, int]]
    owners: Attr[dict[str, Address]] = default({})


async def test_check_does_not_show_keys(db: OdeemContext) -> None:
    """The keys of a dictionary are data too."""
    await db.database["settings"].insert_one(
        {"_id": 1, "limits": {"secret@x": "a"}, "owners": {"secret@x": {}}}
    )
    [found] = await check_documents([Settings], using=db)
    assert found.unreadable == 1 and "limits.*" in {path for path, _ in found.problems}
    assert "secret" not in repr(found)
    owner = {"city": "a", "country": "b", "other": 1}
    await db.database["settings"].replace_one({}, {"limits": {}, "owners": {"secret@x": owner}})
    [found] = await check_documents([Settings], using=db)
    assert (found.unreadable, found.unknown) == (0, {"owners.*.other": 1})


def test_snapshot_is_json(tmp_path: Path) -> None:
    draft_migrations(tmp_path, "start", [Order])
    found: dict[str, Any] = json.loads((tmp_path / "models.json").read_text())
    assert found["collections"]["orders"]["fields"]["lines.*.qty"] == {
        "type": "int",
        "in": [None],
        "required": [None],
    }


async def test_check_reads_models_with_an_alias(db: OdeemContext) -> None:
    class Parcel(Model, collection="parcels"):
        id: Attr[int]
        city: Attr[str] = Field(alias="ciudad")

    await db.database["parcels"].insert_many([{"_id": 1, "city": "x"}, {"_id": 2, "city": 3}])
    [found] = await check_documents([Parcel], using=db)
    assert (found.documents, dict(found.problems)) == (2, {("city", "string_type"): 1})
