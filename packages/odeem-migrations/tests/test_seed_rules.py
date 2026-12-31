"""Where a seed runs, how many times, and what it may update."""

import asyncio
from collections.abc import Callable
from typing import Annotated, Any

import odeem_migrations.runner as runner
import odeem_migrations.seeds as seeds_module
import pytest
from odeem import Attr, BsonName, Embedded, Internal, Model, OdeemContext, Revision, default
from odeem.errors import NotFoundError, PartialWriteError
from odeem_migrations import (
    ChangedSeedError,
    DropIndex,
    EnvironmentMismatchError,
    InvalidMigrationError,
    InvalidSeedError,
    MigrationLockedError,
    Seed,
    SeedGroup,
    SeedResult,
    get_environment,
    load_seeds,
    seed,
    set_environment,
)
from odeem_migrations.steps import ENVIRONMENT, RESERVED, SEEDS
from pymongo import AsyncMongoClient
from pymongo.asynchronous.collection import AsyncCollection


class Secret(Embedded):
    label: Attr[str] = default("")
    hash: Attr[Annotated[str, Internal()]]


class Login(Embedded):
    secrets: Attr[list[Secret]]


class Address(Embedded):
    city: Attr[str]


class Account(Model, collection="accounts"):
    id: Attr[str]
    name: Attr[Annotated[str, BsonName("n")]]
    level: Attr[int] = default(1)
    password: Attr[Annotated[str, Internal()]] = default("")
    login: Attr[Login | None] = default(None)
    address: Attr[Address | None] = default(None)
    home: Attr[Address] = default(Address(city=""))
    revision: Attr[Annotated[int, Revision()]] = default(0)


ANA = Account(id="ana", name="Ana", level=5, password="first")


def group(*seeds: Seed[Any], id: str = "a", **options: Any) -> SeedGroup:
    return SeedGroup(id, *seeds, **{"environments": ["*"], **options})


async def stored(db: OdeemContext) -> list[dict[str, Any]]:
    return await db.database["accounts"].find().sort("_id").to_list()


# ------------------------------------------------------------------------------ environment


async def test_environments(db: OdeemContext) -> None:
    base = group(Seed(Account, [ANA]), id="base")
    demo = group(Seed(Account, [Account(id="x", name="x")]), id="demo", environments=["dev", "qa"])

    async def ran(**options: Any) -> list[str]:
        results = await seed([base, demo], using=db, **options)
        assert all(r.skipped in (None, "environment") for r in results)
        return [r.id for r in results if not r.skipped]

    assert await get_environment(using=db) is None
    assert await ran() == ["base"]
    for options in ({"environment": "dev"}, {"only": ["demo"]}, {"only": "demo", "dry_run": True}):
        with pytest.raises(EnvironmentMismatchError, match="`odeem-migrations environment NAME`"):
            await ran(**options)
    # Neither the seeds nor asking for one records it.
    assert ENVIRONMENT not in await db.database.list_collection_names()

    await set_environment("dev", using=db)
    assert await get_environment(using=db) == "dev"
    assert await ran() == await ran(environment="dev") == await ran(dry_run=True)
    assert await ran() == ["base", "demo"]
    assert await ran(only=["demo"]) == ["demo"]
    await db.database["accounts"].delete_many({})
    with pytest.raises(EnvironmentMismatchError, match="'production': this database is 'dev'"):
        await ran(environment="production")
    await set_environment("production", replace="dev", using=db)
    with pytest.raises(EnvironmentMismatchError, match="demo: it is only for .* dev, qa, and"):
        await ran(only=["demo", "base"])
    assert await stored(db) == []
    assert await ran() == ["base"]
    with pytest.raises(InvalidSeedError, match="no seed other"):
        await ran(only=["other"])


async def test_recording_the_environment(db: OdeemContext) -> None:
    for name in ("Dev", "dev ", "", "*", "dev\n", "á"):
        with pytest.raises(EnvironmentMismatchError, match="only has a-z"):
            await set_environment(name, using=db)
        with pytest.raises(InvalidSeedError, match="names with only a-z"):
            group(Seed(Account, []), environments=["dev", name])
    with pytest.raises(EnvironmentMismatchError, match="is not 'dev'"):
        await set_environment("qa", replace="dev", using=db)
    results = await asyncio.gather(
        *(set_environment(name, using=db) for name in ("dev", "qa", "dev", "qa")),
        return_exceptions=True,
    )
    current = await get_environment(using=db)
    failed = [r for r in results if r is not None]
    assert len(failed) == 2 and all(isinstance(r, EnvironmentMismatchError) for r in failed)
    # Of several that change it at once, only one saw what it replaces.
    results = await asyncio.gather(
        *(set_environment(f"new{i}", replace=current, using=db) for i in range(4)),
        return_exceptions=True,
    )
    assert results.count(None) == 1
    assert await get_environment(using=db) == f"new{results.index(None)}"


@pytest.mark.parametrize(
    "documents",
    [
        [{"_id": "environment", "name": "dev"}, {"_id": "other", "name": "dev"}],
        [{"_id": "other", "name": "dev"}],
        [{"_id": "environment"}],
        [{"_id": "environment", "name": "dev", "more": 1}],
        [{"_id": "environment", "name": "SECRET"}],
        [{"_id": "environment", "name": ["dev"]}],
    ],
)
async def test_a_record_that_is_not_understood(
    db: OdeemContext, documents: list[dict[str, Any]]
) -> None:
    await db.database[ENVIRONMENT].insert_many(documents)
    for run in (
        lambda: seed([group(Seed(Account, [ANA]))], using=db),
        lambda: seed([group(Seed(Account, [ANA]))], using=db, dry_run=True),
        lambda: set_environment("dev", using=db),
        lambda: set_environment("qa", replace="dev", using=db),
    ):
        with pytest.raises(EnvironmentMismatchError, match="could be any environment") as caught:
            await run()
        assert "SECRET" not in str(caught.value)
    assert await stored(db) == []
    assert await db.database[ENVIRONMENT].find().to_list() == documents


def test_a_file_says_where(tmp_path: Any) -> None:
    file = tmp_path / "a.py"
    head = "from odeem_migrations import Seed\nfrom odeem import Attr, Model\n"
    head += "class R(Model): id: Attr[int]\nseeds = [Seed(R, [])]\n"
    for line, message in (
        ("", "says where it runs"),
        ("environments = []", "says where it runs"),
        ('environments = ["*", "dev"]', "alone"),
        ('environments = ["Dev"]', "alone"),
        ('environments = ["*"]\nonce = 1', "`once` is True or False"),
    ):
        file.write_text(head + line)
        with pytest.raises(InvalidSeedError, match=f"^a: .*{message}"):
            load_seeds(tmp_path)
    file.write_text(head + 'environments = ["dev", "test"]\nonce = True')
    [found] = load_seeds(tmp_path)
    assert (found.environments, found.once) == (("dev", "test"), True)


def test_reserved_collections() -> None:
    assert len(RESERVED) == 4
    for name in RESERVED:
        model = type("Reserved", (Model,), {"__annotations__": {"id": Attr[int]}}, collection=name)
        with pytest.raises(InvalidSeedError, match="belongs to odeem-migrations"):
            Seed(model, [])
        with pytest.raises(InvalidMigrationError, match="belongs to odeem-migrations"):
            DropIndex(name, "x", [("x", 1)])


# ---------------------------------------------------------------------- fields to update


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (lambda: Seed(Account, [], update=[]), "at least one"),
        (lambda: Seed(Account, [], update=[Account.name, Account.name]), "each field once"),
        (lambda: Seed(Account, [], update=[Account.id]), "cannot have id"),
        (lambda: Seed(Account, [], update=[Account.revision]), "cannot have revision"),
        (lambda: Seed(Account, [], key=[Account.name], update=[Account.name]), "cannot have name"),
        (lambda: Seed(Account, [], update=["name"]), "`update` is a list of its own"),  # type: ignore[list-item]
        (lambda: Seed(Account, [], update=Account.name), "`update` is a list"),  # type: ignore[arg-type]
        (lambda: Seed(Account, [], update=[Account.home.at(Address.city)]), "`update` is a list"),
    ],
)
def test_fields_that_cannot_be_updated(build: Callable[[], Any], message: str) -> None:
    with pytest.raises(InvalidSeedError, match=message):
        build()


async def test_update_only_some_fields(db: OdeemContext) -> None:
    accounts = db.database["accounts"]
    await seed([group(Seed(Account, [ANA]))], using=db)
    await accounts.update_one({"_id": "ana"}, {"$set": {"password": "changed", "n": "x"}})
    again = Account(id="ana", name="Ana B", level=9, password="first")
    one = group(Seed(Account, [again], update=[Account.name]))
    [result] = await seed([one], using=db)
    assert result == SeedResult("a", 0, 1, 0)
    [ana] = await stored(db)
    assert (ana["n"], ana["level"], ana["password"], ana["revision"]) == ("Ana B", 5, "changed", 1)
    assert await seed([one], using=db) == (SeedResult("a", 0, 0, 1),)
    # Naming it is saying that it is on purpose.
    [result] = await seed([group(Seed(Account, [again], update=[Account.password]))], using=db)
    assert result.updated == 1 and (await stored(db))[0]["password"] == "first"


async def test_update_true_refuses_internal_fields(db: OdeemContext) -> None:
    nested = Account(id="b", name="b", login=Login(secrets=[Secret(hash="SECRET")]))
    for account, name in ((ANA, "password"), (nested, "login")):
        with pytest.raises(InvalidSeedError, match=f"would also write {name}, which") as caught:
            await seed([group(Seed(Account, [account], update=True))], using=db)
        assert "SECRET" not in str(caught.value)
    assert await stored(db) == []
    # Those that it does not give are not written, so they do not matter.
    plain = Account(id="c", name="c", address=Address(city="x"))
    [result] = await seed([group(Seed(Account, [plain], update=True))], using=db)
    assert result.inserted == 1


async def test_a_stored_document_that_breaks_a_rule(db: OdeemContext) -> None:
    documents = [
        {"_id": "ana", "n": "old", "level": 1, "revision": 0},
        {"_id": "bad", "n": "old", "level": "SECRET", "revision": 0},
    ]
    await db.database["accounts"].insert_many(documents)
    accounts = [Account(id=id, name="new") for id in ("ana", "bad")]
    with pytest.raises(InvalidSeedError, match="^Account: level: int_parsing") as caught:
        await seed([group(Seed(Account, accounts, update=[Account.name]))], using=db)
    assert "SECRET" not in "".join([str(caught.value), *caught.value.__notes__])
    assert await stored(db) == documents


async def test_a_save_at_the_same_time(db: OdeemContext, monkeypatch: pytest.MonkeyPatch) -> None:
    await seed([group(Seed(Account, [ANA]))], using=db)
    original = Account.save_many

    async def slower(entities: Any, **options: Any) -> Any:
        async with db:
            ana = await Account.find().where(Account.id.eq("ana")).one()
            ana.level = 7
            await ana.save()
        return await original(entities, **options)

    monkeypatch.setattr(Account, "save_many", slower)
    changed = Seed(Account, [Account(id="ana", name="new")], update=[Account.name])
    with pytest.raises(PartialWriteError, match="RevisionConflict"):
        await seed([group(changed)], using=db)
    [ana] = await stored(db)
    assert (ana["n"], ana["level"]) == ("Ana", 7)
    monkeypatch.undo()
    await seed([group(changed)], using=db)
    [ana] = await stored(db)
    assert (ana["n"], ana["level"]) == ("new", 7)


# ----------------------------------------------------------------------------------- once


async def test_once(db: OdeemContext) -> None:
    accounts = db.database["accounts"]
    admin = group(Seed(Account, [ANA]), id="admin", once=True)
    other = group(Seed(Account, [Account(id="z", name="z")]), id="other")
    assert (await seed([admin, other], using=db, dry_run=True))[0].inserted == 1
    assert SEEDS not in await db.database.list_collection_names()
    assert (await seed([admin, other], using=db))[0].inserted == 1
    [entry] = await db.database[SEEDS].find().to_list()
    assert entry.keys() == {"_id", "digest", "started_at", "finished_at", "token"}
    await accounts.delete_many({})
    for dry_run in (True, False):
        first, second = await seed([admin, other], using=db, dry_run=dry_run)
        assert first == SeedResult("admin", 0, 0, 0, "finished") and second.inserted == 1
    assert [a["_id"] for a in await stored(db)] == ["z"]


def edits() -> list[SeedGroup]:
    bea = Account(id="bea", name="b")
    return [
        group(Seed(Account, [bea]), once=True),
        group(Seed(Account, [ANA, bea]), once=True),
        group(Seed(Account, [ANA], update=[Account.name]), once=True),
        group(Seed(Account, [ANA], key=[Account.name]), once=True),
        group(Seed(Account, [ANA]), Seed(Account, []), once=True),
    ]


@pytest.mark.parametrize("edited", edits())
async def test_an_edit_of_one_that_runs_once(db: OdeemContext, edited: SeedGroup) -> None:
    await db.database["accounts"].create_index("n", unique=True)
    original = group(Seed(Account, [ANA]), once=True)
    await seed([original], using=db)
    other = group(Seed(Account, [Account(id="z", name="z")]), id="other")
    for options in ({}, {"accept_edits": ["a"]}, {"dry_run": True}):
        with pytest.raises(ChangedSeedError, match="a: it runs once .* write another one"):
            await seed([other, edited], using=db, **options)
    assert [a["_id"] for a in await stored(db)] == ["ana"]
    # With another value it is the same one.
    same = Account(id="ana", name="Ana", password="another")
    assert (await seed([group(Seed(Account, [same]), once=True)], using=db))[0].skipped

    await db.database[SEEDS].update_one({}, {"$unset": {"finished_at": ""}})
    for options in ({}, {"dry_run": True}):
        with pytest.raises(ChangedSeedError, match="a: it was edited after it started"):
            await seed([other, edited], using=db, **options)
    with pytest.raises(InvalidSeedError, match="no seed b"):
        await seed([edited], accept_edits=["b"], using=db)
    await seed([edited], accept_edits=["a"], using=db)
    assert (await seed([edited], using=db))[0].skipped == "finished"
    with pytest.raises(ChangedSeedError):
        await seed([original], using=db)


def test_the_order_is_not_an_edit() -> None:
    bea = Account(id="bea", name="b")
    first, second, other = (
        seeds_module._digest([(s, seeds_module._prepare(s))])
        for s in (
            Seed(Account, [ANA, bea], update=[Account.name, Account.level]),
            Seed(Account, [bea, ANA], update=[Account.level, Account.name]),
            Seed(Account, [bea, ANA], update=[Account.level]),
        )
    )
    assert first == second != other


class Crash(BaseException):
    pass


@pytest.mark.parametrize("after", [False, True])
async def test_crash_at_every_write_of_once(
    db: OdeemContext, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    """The process dies before or after each write. The next one adds what is missing."""
    writes, limit = 0, -1

    def crashing(method: Any) -> Any:
        async def call(self: Any, *arguments: Any, **options: Any) -> Any:
            nonlocal writes
            writes += 1
            if writes > limit >= 0 and not (after and writes == limit + 1):
                raise Crash
            result = await method(self, *arguments, **options)
            if after and writes == limit + 1:
                raise Crash
            return result

        return call

    for name in ("update_one", "insert_many", "find_one_and_update"):
        monkeypatch.setattr(AsyncCollection, name, crashing(getattr(AsyncCollection, name)))
    monkeypatch.setattr(AsyncMongoClient, "bulk_write", crashing(AsyncMongoClient.bulk_write))
    monkeypatch.setattr(seeds_module, "_BATCH", 2)
    accounts, records = db.database["accounts"], db.database[SEEDS]
    people = [Account(id=str(i), name="new") for i in range(3)]
    once = group(Seed(Account, people, update=[Account.name]), once=True)
    crashes = finished = 0
    for crash_at in range(50):
        writes, limit = 0, -1
        for collection in (accounts, records, db.database[runner.LOCK]):
            await collection.delete_many({})
        await accounts.insert_one({"_id": "0", "n": "old", "revision": 0})
        writes, limit = 0, crash_at
        try:
            await seed([once], using=db)
        except Crash:
            crashes += 1
        else:
            break
        limit = -1
        await db.database[runner.LOCK].update_many({}, {"$unset": {"expires_at": ""}})
        entry = await records.find_one({"_id": "a"}) or {}
        if done := "finished_at" in entry:
            finished += 1
        elif await accounts.count_documents({}) > 1:
            assert "started_at" in entry
        # Until it finishes, what is deleted meanwhile is added again. Afterwards it is not.
        await accounts.delete_one({"_id": "1"})
        [result] = await seed([once], using=db)
        assert (result.skipped == "finished") == done
        names = [(a["_id"], a["n"]) for a in await stored(db)]
        assert names == [(str(i), "new") for i in range(3) if not (done and i == 1)]
    # Lock, start, two batches with their insertions and one update, finish and unlock.
    assert crashes >= 7 and finished >= 1


async def test_who_lost_the_lock_does_not_finish(db: OdeemContext) -> None:
    """Another process took the lock and went on. The slow one cannot record that it ended."""
    records = db.database[SEEDS]

    once = group(Seed(Account, [ANA]), once=True)
    await seed([once], using=db)
    await records.update_one({}, {"$unset": {"finished_at": ""}, "$inc": {"token": 5}})
    with pytest.raises(MigrationLockedError, match="lost"):
        await seed([once], using=db)
    assert "finished_at" not in (await records.find_one() or {})


async def test_concurrent_once(db: OdeemContext) -> None:
    once = group(
        Seed(Account, lambda: [Account(id=str(i), name="n") for i in range(600)]), once=True
    )
    results = await asyncio.gather(
        *(seed([once], using=db) for _ in range(4)), return_exceptions=True
    )
    done = [r for r in results if not isinstance(r, BaseException)]
    assert sum(r[0].inserted for r in done) == 600
    assert all(isinstance(r, MigrationLockedError) for r in results if isinstance(r, BaseException))


async def test_a_document_removed_while_updating(db: OdeemContext) -> None:
    await seed([group(Seed(Account, [ANA]))], using=db)
    async with db:
        scope = runner.Scope(db, None)
        items = seeds_module._prepare(Seed(Account, [ANA], update=[Account.name]))
        with pytest.raises(NotFoundError):
            await seeds_module._update(scope, Account, [("gone", items[0])])
