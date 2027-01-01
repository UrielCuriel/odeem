"""Seeds against a real MongoDB, and separate from migrations."""

import asyncio
import os
import subprocess
import sys
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import pytest
from odeem import (
    Attr,
    BsonName,
    Contract,
    CreatedAt,
    Embedded,
    Generated,
    Id,
    Index,
    Model,
    OdeemContext,
    Revision,
    UpdatedAt,
    default,
    transaction,
)
from odeem.errors import OdeemError, TransactionError
from odeem_migrations import (
    DuplicateValuesError,
    InvalidSeedError,
    MigrationError,
    Seed,
    SeedGroup,
    SeedWriteError,
    create_indexes,
    load_seeds,
    new_seed,
    seed,
)
from pydantic import Field


class Role(Model, collection="roles"):
    id: Attr[str]
    name: Attr[str]
    level: Attr[int] = default(1)


class Limits(Embedded):
    users: Attr[int]


class Plan(Model, collection="plans"):
    id: Attr[Annotated[Id, Generated()]]
    code: Attr[str]
    region: Attr[str] = default("mx")
    limits: Attr[Limits]
    note: Attr[Annotated[str, BsonName("n")]] = default("")
    revision: Attr[Annotated[int, Revision()]] = default(0)
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        return (
            Index(cls.note.asc(), unique=True),
            Index(cls.code.asc(), cls.region.asc(), unique=True),
        )


class PlanCreate(Contract[Plan]):
    code: str
    region: str = "mx"
    limits: Limits
    note: str = ""


ROLES = [Role(id="admin", name="Administrator"), Role(id="reader", name="Reader", level=0)]


def plan(code: str, users: int, **fields: Any) -> PlanCreate:
    return PlanCreate(code=code, limits=Limits(users=users), **fields)


async def counts(db: OdeemContext, *seeds: Seed[Any], **options: Any) -> tuple[int, int, int]:
    [result] = await seed([SeedGroup("a", *seeds, environments=["*"])], using=db, **options)
    return result.inserted, result.updated, result.unchanged


async def test_adds_only_what_is_missing(db: OdeemContext) -> None:
    roles = db.database["roles"]
    await roles.insert_one({"_id": "admin", "name": "Jefe", "level": 9})
    assert await counts(db, Seed(Role, ROLES), dry_run=True) == (1, 0, 1)
    assert await roles.count_documents({}) == 1
    assert await counts(db, Seed(Role, ROLES)) == (1, 0, 1)
    assert await roles.find().sort("_id").to_list() == [
        {"_id": "admin", "name": "Jefe", "level": 9},
        {"_id": "reader", "name": "Reader", "level": 0},
    ]
    assert await counts(db, Seed(Role, ROLES)) == (0, 0, 2)
    assert "odeem_migrations" not in await db.database.list_collection_names()


async def test_update_writes_only_what_the_seed_gives(db: OdeemContext) -> None:
    roles = db.database["roles"]
    await roles.insert_one({"_id": "admin", "name": "Jefe", "level": 9, "extra": 1})
    assert await counts(db, Seed(Role, ROLES, update=True), dry_run=True) == (1, 1, 0)
    assert await counts(db, Seed(Role, ROLES, update=True)) == (1, 1, 0)
    assert await roles.find_one({"_id": "admin"}) == {
        "_id": "admin", "name": "Administrator", "level": 9, "extra": 1,
    }  # fmt: skip
    assert await counts(db, Seed(Role, ROLES, update=True)) == (0, 0, 2)


async def test_contracts_with_a_key(db: OdeemContext) -> None:
    """Odeem still takes care of the revision and the dates."""

    def seeds(users: int) -> Seed[Plan]:
        plans = [plan("a", users, note="1"), plan("a", 5, region="us", note="2")]
        return Seed(Plan, plans, key=[Plan.code, Plan.region], update=True)

    with pytest.raises(InvalidSeedError, match="code, region"):
        await counts(db, seeds(1))
    plans = [plan("a", 1, region="mx", note="1"), plan("a", 5, region="us", note="2")]
    both = Seed(Plan, plans, key=[Plan.code, Plan.region], update=True)
    # Without it, the application could add the same one at the same time.
    with pytest.raises(InvalidSeedError, match="needs a unique index on code, region"):
        await counts(db, both)
    async with db:
        await create_indexes(await Plan.inspect_indexes())
    with pytest.raises(InvalidSeedError, match="needs a unique index on code,"):
        await counts(db, Seed(Plan, plans[:1], key=[Plan.code]))
    assert await counts(db, both) == (2, 0, 0)
    async with db:
        before = await Plan.find().where(Plan.region.eq("mx")).one()
    plans = [plan("a", 3, region="mx"), *plans[1:]]
    both = Seed(Plan, plans, key=[Plan.code, Plan.region], update=True)
    assert await counts(db, both) == (0, 1, 1)
    async with db:
        after = await Plan.find().where(Plan.region.eq("mx")).one()
    assert (after.id, after.limits.users, after.note) == (before.id, 3, "1")
    assert after.revision == before.revision + 1 and after.updated_at > before.updated_at
    assert after.created_at == before.created_at


@pytest.mark.parametrize(
    ("build", "message"),
    [
        # Each run would generate another identity and add it again.
        (lambda: Seed(Plan, [plan("a", 1)]), "give every document a value for id"),
        (lambda: Seed(Role, [ROLES[0], ROLES[0]]), "same key"),
        (lambda: Seed(Role, ROLES, key=[Plan.code]), "its own fields"),
        (lambda: Seed(Role, [plan("a", 1)]), "contract"),
        (lambda: Seed(Plan, [plan("a", 1)], key=[Plan.limits]), "cannot be a key"),
        (lambda: Seed(Role, [{"id": "a"}]), "instances or contracts"),
        (lambda: SeedGroup("a", environments=["*"]), "list of seeds"),
        (lambda: SeedGroup("a", Seed(Role, ROLES), environments="dev"), "list of names"),
    ],
)
async def test_mistakes(db: OdeemContext, build: Callable[[], Any], message: str) -> None:
    with pytest.raises(OdeemError, match=message):
        built = build()
        await seed(
            [built if isinstance(built, SeedGroup) else SeedGroup("a", built, environments=["*"])],
            using=db,
        )
    assert await db.database.list_collection_names() in ([], ["odeem_migrations_lock"])


async def test_nothing_is_written_if_one_is_invalid(db: OdeemContext) -> None:
    changed = Role(id="x", name="x")
    changed.level = "secret"  # type: ignore[assignment]
    with pytest.raises(InvalidSeedError, match="^Role: level: int_parsing") as caught:
        await counts(db, Seed(Role, [*ROLES, changed]))
    assert caught.value.__notes__ == ["In seed 'a'"]
    assert "secret" not in str(caught.value) and caught.value.__suppress_context__
    assert await db.database["roles"].count_documents({}) == 0


async def test_conflict_with_stored_data(db: OdeemContext) -> None:
    async with db:
        await create_indexes(await Plan.inspect_indexes())
    await counts(
        db, Seed(Plan, [plan("a", 1, region="mx", note="secret")], key=[Plan.code, Plan.region])
    )
    with pytest.raises(DuplicateValuesError, match="1 documents repeat the value of n,") as caught:
        await counts(
            db,
            Seed(
                Plan,
                [plan("b", 1, region="mx", note="secret"), plan("c", 1, region="mx", note="x")],
                key=[Plan.code, Plan.region],
            ),
        )
    assert "secret" not in str(caught.value) and caught.value.__suppress_context__
    # A mix of reasons is not told as if it were only one.
    validator = {"level": {"$lt": 5}}
    await db.database.create_collection("roles", validator=validator)
    await db.database["roles"].create_index("name", unique=True)
    roles = [*ROLES, Role(id="x", name="Reader"), Role(id="y", name="secret", level=9)]
    with pytest.raises(SeedWriteError, match="rejected 2 documents, with the codes 121, 11000"):
        await counts(db, Seed(Role, roles))
    assert await db.database["roles"].count_documents({}) == 2


async def test_every_group_is_validated_first(db: OdeemContext) -> None:
    good = SeedGroup("a", Seed(Role, ROLES), environments=["*"])
    bad = SeedGroup("b", Seed(Role, [ROLES[0], ROLES[0]]), environments=["*"])
    with pytest.raises(InvalidSeedError, match="same key"):
        await seed([good, bad], using=db)
    with pytest.raises(InvalidSeedError, match="a: two groups have the same id"):
        await seed([good, SeedGroup("a", Seed(Role, []), environments=["*"])], using=db)
    assert await db.database["roles"].count_documents({}) == 0


async def test_says_what_was_done_before_failing(db: OdeemContext) -> None:
    await db.database.create_collection("plans", validator={"code": "a"})
    async with db:
        await create_indexes(await Plan.inspect_indexes())
    plans = Seed(Plan, [plan("b", 1, region="mx")], key=[Plan.code, Plan.region])
    with pytest.raises(SeedWriteError) as caught:
        await seed(
            [
                SeedGroup("a", Seed(Role, ROLES), environments=["*"]),
                SeedGroup("b", plans, environments=["*"]),
            ],
            using=db,
        )
    assert caught.value.__notes__[1:] == ["Already done in 'a': 2 added, 0 updated"]


async def test_dry_run_does_not_need_the_lock(db: OdeemContext) -> None:
    assert await counts(db, Seed(Role, ROLES), dry_run=True) == (2, 0, 0)
    assert await db.database.list_collection_names() == []


async def test_generated_and_concurrent(db: OdeemContext) -> None:
    """With more than one batch, and without duplicates even if several run at once."""
    calls = 0

    def many() -> Iterable[Role]:
        nonlocal calls
        calls += 1
        return (Role(id=f"{i:04}", name="n") for i in range(1200))

    group = SeedGroup("a", Seed(Role, many), environments=["*"])
    assert calls == 0
    results = await asyncio.gather(
        *(seed([group], using=db) for _ in range(3)), return_exceptions=True
    )
    assert any(not isinstance(r, BaseException) for r in results)
    assert await db.database["roles"].count_documents({}) == 1200
    generator = Seed(Role, (Role(id=str(i), name="n") for i in range(2)))
    assert await counts(db, generator) == (2, 0, 0)
    assert await counts(db, generator) == (0, 0, 2)


async def test_not_in_a_transaction(db: OdeemContext) -> None:
    async with db, transaction():
        with pytest.raises(TransactionError):
            await seed([SeedGroup("a", Seed(Role, ROLES), environments=["*"])])


def test_files(tmp_path: Path) -> None:
    path = new_seed(tmp_path / "seeds", "demo data")
    assert path.name == "demo_data.py"
    with pytest.raises(InvalidSeedError, match="list of seeds"):
        load_seeds(path.parent)
    good = path.read_text().replace("environments = []", 'environments = ["*"]')
    path.write_text(path.read_text().replace("seeds = []", "seeds = [1]"))
    with pytest.raises(InvalidSeedError, match="list of seeds"):
        load_seeds(path.parent)
    assert "# once = True" in good
    path.write_text("up = []")
    with pytest.raises(InvalidSeedError, match="demo_data.py: it needs a list named `seeds`"):
        load_seeds(path.parent)
    with pytest.raises(InvalidSeedError, match="no directory"):
        load_seeds(tmp_path / "other")


def test_an_invalid_file_does_not_show_the_value(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        "from odeem import Attr, Model\n"
        "class Role(Model): id: Attr[int]\n"
        "seeds = [Role(id='secret')]\n"
    )
    with pytest.raises(MigrationError, match="^a.py: Role: id: int_parsing$"):
        load_seeds(tmp_path)
    (tmp_path / "a.py").write_text(
        "from odeem import Attr, Model\n"
        "class Role(Model): id: Attr[dict[str, int]]\n"
        "seeds = [Role(id={'secret@x': 'a'})]\n"
    )
    with pytest.raises(MigrationError, match=r"^a.py: Role: id\.\*: int_parsing$"):
        load_seeds(tmp_path)


async def test_command(db: OdeemContext, tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        f'[tool.odeem-migrations]\ndatabase = "{db.database.name}"\n'
    )
    (tmp_path / "shop.py").write_text(
        "from odeem import Attr, Model\n"
        'class Role(Model, collection="roles"):\n    id: Attr[str]\n    name: Attr[str]\n'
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

    for name, where in (("roles", '["*"]'), ("demo", '["dev"]')):
        assert f"created   seeds/{name}.py" in run("new", name, "--seed")
        file = tmp_path / "seeds" / f"{name}.py"
        text = file.read_text().replace("import Seed", "import Seed\nfrom shop import Role")
        text = text.replace("environments = []", f"environments = {where}")
        file.write_text(
            text.replace("\nseeds = []", f'\nseeds = [Seed(Role, [Role(id="{name}", name="n")])]')
        )
    assert "would run roles  1 added" in run("seed", "--dry-run")
    # Without a migrations folder: they do not depend on it.
    out = run("seed")
    assert "skipped   demo  only for dev" in out and "seeded    roles  1 added" in out
    assert "has no environment" in run("environment")
    for arguments in (["demo"], ["--env", "dev"]):
        assert "environment NAME" in run("seed", *arguments, code=1)
    assert run("environment", "dev") == run("environment") == "dev\n"
    demo = tmp_path / "seeds" / "demo.py"
    demo.write_text(demo.read_text().replace("# once = True", "once = True"))
    out = run("seed", "--env", "dev")
    assert "demo  1 added" in out and "roles  0 added, 0 updated, 1 unchanged" in out
    await db.database["roles"].delete_many({})
    out = run("seed")
    assert "skipped   demo  it runs once" in out and "roles  1 added" in out
    demo.write_text(demo.read_text().replace('id="demo"', 'id="other"'))
    assert "demo: it runs once" in run("seed", "--accept-edit", "demo", code=1)
    assert "already 'dev'" in run("environment", "staging", code=1)
    assert "Give the new name" in run("environment", "--replace", "dev", code=1)
    assert run("environment", "staging", "--replace", "dev") == "staging\n"
    assert "staging" in run("seed", "--env", "dev", code=1)
    assert await db.database["roles"].count_documents({}) == 1


async def test_a_model_with_an_alias(db: OdeemContext) -> None:
    class Region(Model, collection="regions"):
        id: Attr[str]
        name: Attr[str] = Field(alias="nombre")

    region = Region.model_validate({"id": "mx", "nombre": "Mexico"})
    assert await counts(db, Seed(Region, lambda: [region])) == (1, 0, 0)
    assert await db.database["regions"].find_one() == {"_id": "mx", "name": "Mexico"}
