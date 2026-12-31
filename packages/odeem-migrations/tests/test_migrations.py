"""Migraciones contra MongoDB real."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import replace
from typing import Annotated, Any

import odeem_migrations.runner as runner
import odeem_migrations.steps as steps
import pytest
from databases import _database
from odeem import Attr, Index, Model, OdeemContext, Revision, default, transaction
from odeem.errors import NoActiveContextError, StaleDocumentError, TransactionError
from odeem_migrations import (
    TODO,
    AddField,
    ChangedMigrationError,
    DropField,
    DropIndex,
    DuplicateValuesError,
    IndexConflictError,
    InvalidMigrationError,
    IrreversibleMigrationError,
    Migration,
    MigrationLockedError,
    MigrationOrderError,
    Rename,
    Run,
    StillPendingError,
    Transform,
    UnconfirmedMigrationError,
    Update,
    create_indexes,
    inspect_migrations,
    migrate,
    revert,
)
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.monitoring import CommandListener

NO_CENTS = {"price_cents": {"$exists": False}}
CENTS = Update("products", NO_CENTS, {"price_cents": {"$multiply": ["$price", 100]}})
DROP_PRICE = DropField("products", "price", requires={"price_cents": {"$exists": True}})


def to_cents(document: dict[str, Any]) -> dict[str, Any]:
    return {"price_cents": document["price"] * 100}


def transform(apply: Callable[[dict[str, Any]], Any] = to_cents, batch: int = 10) -> Transform:
    return Transform("products", NO_CENTS, ["price", "price_cents"], apply, batch)


async def seed(db: OdeemContext, count: int = 25) -> None:
    await db.database["products"].insert_many([{"_id": i, "price": i} for i in range(count)])


async def products(db: OdeemContext) -> list[dict[str, Any]]:
    return await db.database["products"].find().sort("_id").to_list()


async def assert_migrated(db: OdeemContext, count: int = 25) -> None:
    assert await products(db) == [
        {"_id": i, "price": i, "price_cents": i * 100} for i in range(count)
    ]


@pytest.fixture(params=["ODEEM_MONGO_RS", "ODEEM_MONGO_STANDALONE"])
async def anywhere(request: pytest.FixtureRequest) -> AsyncIterator[OdeemContext]:
    """Nothing depends on transactions, so a standalone server also works."""
    async for context in _database(request.param):
        yield context


# ---------------------------------------------------------------------------- declaration


@pytest.mark.parametrize(
    "build",
    [
        lambda: Migration("0001"),
        lambda: Migration("", CENTS),
        lambda: Update("products", {}, {"a": 1}),
        lambda: Update("products", NO_CENTS, {}),
        lambda: Update("products", NO_CENTS, {"$unset": "price"}),
        lambda: Update("products", NO_CENTS, {"a": {"$cond": [True, "$$REMOVE", 1]}}),
        lambda: Transform("products", {}, ["price"], to_cents),
        lambda: Transform("products", NO_CENTS, [], to_cents),
        lambda: Transform("products", NO_CENTS, "price", to_cents),
        lambda: Transform("products", NO_CENTS, ["a.b"], to_cents),
        lambda: transform(batch=0),
        lambda: DropField("products", "_id"),
        lambda: DropField("products", "tags.*.name"),
        lambda: AddField("products", "stock", TODO),
        lambda: AddField("products", "stock", 0, revision="stock"),
        lambda: Update("products", NO_CENTS, {"a": 1}, revision="a.b"),
        lambda: Transform("products", NO_CENTS, ["a"], to_cents, revision="a"),
        lambda: Update("products", {"a": TODO}, {"b": 1}),
        lambda: Migration("0001", CENTS, requires="0000"),
        lambda: DropField("odeem_migrations", "digest"),
        lambda: DropIndex("odeem_migrations_lock", "a", [("a", 1)]),
    ],
)
def test_invalid_declarations(build: Callable[[], object]) -> None:
    with pytest.raises(InvalidMigrationError):
        build()


def test_literal_is_data() -> None:
    Update("products", NO_CENTS, {"price_cents": {"$literal": "$$REMOVE"}})


async def test_needs_a_context_and_no_transaction(db: OdeemContext) -> None:
    with pytest.raises(NoActiveContextError):
        await migrate([Migration("0001", CENTS)])
    async with db, transaction():
        with pytest.raises(TransactionError):
            await migrate([Migration("0001", CENTS)])


# ------------------------------------------------------------------------------ execution


@pytest.mark.parametrize("step", [CENTS, transform()], ids=["update", "transform"])
async def test_runs_once(anywhere: OdeemContext, step: Update | Transform) -> None:
    await seed(anywhere)
    migrations = [Migration("0001", step)]
    plan = await inspect_migrations(migrations, count=True, using=anywhere)
    assert [(p.state, p.counts) for p in plan.pending] == [("pending", (25,))]
    assert await anywhere.database.list_collection_names() == ["products"]

    [applied] = await migrate(migrations, using=anywhere)
    assert (applied.id, applied.changed) == ("0001", (25,))
    await assert_migrated(anywhere)
    assert await migrate(migrations, using=anywhere) == ()
    plan = await inspect_migrations(migrations, using=anywhere)
    assert plan.migrations[0].state == "applied" and plan.migrations[0].finished_at
    assert (plan.pending, plan.unknown) == ((), ())


async def test_empty_database(db: OdeemContext) -> None:
    migrations = [Migration("0001", CENTS, transform()), Migration("0002", DROP_PRICE)]
    applied = await migrate(migrations, confirm=["0002"], using=db)
    assert [a.changed for a in applied] == [(0, 0), (0,)]


@pytest.mark.parametrize("cancel", [False, True])
async def test_resumes_after_stopping_halfway(anywhere: OdeemContext, cancel: bool) -> None:
    """What is already written is not repeated: multiplying twice would give another value."""
    await seed(anywhere)
    seen: list[int] = []

    def fails(document: dict[str, Any]) -> dict[str, Any]:
        if len(seen) == 15:
            raise asyncio.CancelledError if cancel else RuntimeError("boom")
        seen.append(document["_id"])
        return to_cents(document)

    fails.__qualname__ = to_cents.__qualname__
    expected = asyncio.CancelledError if cancel else RuntimeError
    with pytest.raises(expected) as caught:
        await migrate([Migration("0001", transform(fails))], using=anywhere)
    if not cancel:
        assert caught.value.__notes__ == ["In migration '0001', step 1: Transform('products')"]

    migrations = [Migration("0001", transform())]
    [pending] = (await inspect_migrations(migrations, count=True, using=anywhere)).pending
    assert (pending.state, pending.counts) == ("started", (15,))
    [applied] = await migrate(migrations, using=anywhere)
    assert applied.changed == (15,)
    await assert_migrated(anywhere)


async def test_transform_keeps_concurrent_changes(db: OdeemContext) -> None:
    """A document that changes between the read and the write is read again."""
    from pymongo import MongoClient

    await seed(db)
    host, port = await db.database.client.address or ("", 0)
    calls = 0
    with MongoClient(host, port, directConnection=True) as other:

        def changes_meanwhile(document: dict[str, Any]) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            if document["_id"] == 3 and document["price"] == 3:
                other[db.database.name]["products"].update_one({"_id": 3}, {"$set": {"price": 50}})
            return to_cents(document)

        await migrate([Migration("0001", transform(changes_meanwhile))], using=db)
    assert calls == 26
    assert (await products(db))[3] == {"_id": 3, "price": 50, "price_cents": 5000}


async def test_transform_guards_what_it_read_even_if_modified(db: OdeemContext) -> None:
    """`apply` may modify what it receives; null and missing are not confused."""
    collection = db.database["products"]
    await collection.insert_many([{"tags": ["b", "a"]}, {"tags": None}, {"other": 1}])

    def normalize(document: dict[str, Any]) -> dict[str, Any]:
        tags = document.get("tags") or []
        tags.sort()
        return {"tags": tags, "version": 2}

    step = Transform("products", {"version": {"$ne": 2}}, ["tags", "version"], normalize)
    [applied] = await migrate([Migration("0001", step)], using=db)
    assert applied.changed == (3,)
    assert [d["tags"] for d in await collection.find().sort("_id").to_list()] == [
        ["a", "b"],
        [],
        [],
    ]


@pytest.mark.parametrize(
    ("step", "written"),
    [
        # Repeating it would multiply again, and never end.
        (Update("products", {"price": {"$gt": 0}}, {"price": {"$multiply": ["$price", 100]}}), 0),
        (Update("products", NO_CENTS, {"price_cents": "$missing"}), 0),
        (Transform("products", {"price": {"$gt": 0}}, ["price"], lambda d: {"price": 5}), 0),
        (transform(lambda d: {}), 0),
        # It only fails on some documents: it stops at that batch.
        (transform(lambda d: to_cents(d) if d["_id"] != 5 else {"price": 1}), 9),
    ],
)
async def test_a_step_that_never_finishes_stops(
    db: OdeemContext, step: Update | Transform, written: int
) -> None:
    await seed(db)
    with pytest.raises(StillPendingError):
        await migrate([Migration("0001", step)], using=db)
    assert await db.database["products"].count_documents({"price_cents": {"$exists": 1}}) == written
    if not written:
        assert await products(db) == [{"_id": i, "price": i} for i in range(25)]


async def test_transform_only_writes_declared_fields(db: OdeemContext) -> None:
    await seed(db)
    step = Transform("products", NO_CENTS, ["price"], to_cents)
    with pytest.raises(InvalidMigrationError, match="price_cents"):
        await migrate([Migration("0001", step)], using=db)


# --------------------------------------------------------------------------- destructivas


async def test_destructive_needs_its_name(db: OdeemContext) -> None:
    await seed(db)
    migrations = [Migration("0001", CENTS), Migration("0002", DROP_PRICE)]
    with pytest.raises(UnconfirmedMigrationError, match="0002"):
        await migrate(migrations, confirm=["0001"], using=db)
    assert await db.database.list_collection_names() == ["products"]
    await migrate(migrations, confirm="0002", using=db)
    assert await products(db) == [{"_id": i, "price_cents": i * 100} for i in range(25)]


async def test_what_needs_confirmation(db: OdeemContext) -> None:
    """Your own code always, unless it says otherwise. The other steps, only if they say so."""

    async def nothing(database: Any) -> int:
        return 0

    price = Update("products", NO_CENTS, {"price_cents": 1}, destructive=True)
    pending, fields = {"x": None}, ["x"]
    for step in (
        Run(nothing, nothing),
        price,
        Transform("products", pending, fields, lambda _: {"x": 1}, destructive=True),
    ):
        first = Migration("0001", step)
        with pytest.raises(UnconfirmedMigrationError, match="0001. Confirm it by its id"):
            await migrate([first], using=db)
        # It counts too when it comes only because another one requires it.
        second = Migration("0002", CENTS, requires=["0001"], down=[Run(nothing, nothing)])
        with pytest.raises(UnconfirmedMigrationError, match="0001"):
            await migrate([first, second], only=["0002"], confirm=["0002"], using=db)
        assert await db.database.list_collection_names() == []
    chain = [Migration("0001", price), Migration("0002", price, requires=["0001"])]
    with pytest.raises(UnconfirmedMigrationError, match="0001, 0002"):
        await migrate(chain, only=["0002"], using=db)
    with pytest.raises(UnconfirmedMigrationError, match="indexes: 0002"):
        await migrate(chain, only=["0002"], confirm=["0001"], using=db)
    assert len(await migrate(chain, confirm=["0001", "0002"], using=db)) == 2

    back = Migration("0003", CENTS, down=[Run(nothing, nothing)])
    await migrate([back], using=db)
    with pytest.raises(UnconfirmedMigrationError, match="0003"):
        await revert([back], "0003", using=db)
    await revert([back], "0003", confirm=["0003"], using=db)
    # Saying it later is not an edit, because the step does the same.
    assert Migration("1", price).digest == Migration("1", replace(price, destructive=False)).digest


async def test_drop_field_keeps_what_was_not_copied(db: OdeemContext) -> None:
    await db.database["products"].insert_many([{"_id": 1, "price": 1}, {"_id": 2, "price": 2}])
    await db.database["products"].update_one({"_id": 1}, {"$set": {"price_cents": 100}})
    with pytest.raises(StillPendingError, match="'price'"):
        await migrate([Migration("0001", DROP_PRICE)], confirm=["0001"], using=db)
    assert await products(db) == [{"_id": 1, "price_cents": 100}, {"_id": 2, "price": 2}]


# --------------------------------------------------------------------------- otros pasos


async def test_add_field_and_undo(db: OdeemContext) -> None:
    people = db.database["people"]
    before = [
        {"_id": 1, "a": {"x": 1}},
        {"_id": 2, "a": None},
        {"_id": 3},
        {"_id": 4, "a": {"c": 9}},
    ]
    await people.insert_many(before)
    migration = Migration("0001", AddField("people", "a.c", 0), AddField("people", "n", "$x"))
    assert (await migrate([migration], using=db))[0].changed == (1, 4)
    assert await people.find_one({"_id": 1}) == {"_id": 1, "a": {"x": 1, "c": 0}, "n": "$x"}
    assert await people.find_one({"_id": 2}) == {"_id": 2, "a": None, "n": "$x"}
    with pytest.raises(UnconfirmedMigrationError):
        await revert([migration], "0001", using=db)
    await revert([migration], "0001", confirm=["0001"], using=db)
    assert await people.find_one({"_id": 1}) == {"_id": 1, "a": {"x": 1}}


async def test_rename_and_undo(db: OdeemContext) -> None:
    await seed(db)
    migration = Migration("0001", Rename("products", "price", "cost"))
    await migrate([migration], using=db)
    assert (await products(db))[3] == {"_id": 3, "cost": 3}
    assert (await revert([migration], "0001", using=db)).changed == (25,)
    assert (await products(db))[3] == {"_id": 3, "price": 3}


async def test_rename_does_not_overwrite(db: OdeemContext) -> None:
    await db.database["products"].insert_many([{"_id": 1, "a": 1, "b": 2}, {"_id": 2, "a": 1}])
    with pytest.raises(StillPendingError, match="both 'a' and 'b'"):
        await migrate([Migration("0001", Rename("products", "a", "b"))], using=db)
    assert await products(db) == [{"_id": 1, "a": 1, "b": 2}, {"_id": 2, "b": 1}]


async def test_run_with_two_collections(db: OdeemContext) -> None:
    await seed(db, 3)
    left = 0

    async def pending(database: Any) -> int:
        return await database["products"].count_documents({"stock": {"$exists": False}})

    async def copy(database: Any) -> None:
        async for product in database["products"].find({"stock": {"$exists": False}}).skip(left):
            stock = await database["stock"].count_documents({"product": product["_id"]})
            await database["products"].update_one(
                {"_id": product["_id"]}, {"$set": {"stock": stock}}
            )

    await db.database["stock"].insert_many([{"product": 1}, {"product": 1}])
    left = 1
    with pytest.raises(StillPendingError, match="copy"):
        await migrate([Migration("0001", Run(copy, pending, destructive=False))], using=db)
    left = 0
    assert (await migrate([Migration("0001", Run(copy, pending, destructive=False))], using=db))[
        0
    ].changed == (1,)
    assert [p["stock"] for p in await products(db)] == [0, 2, 0]


# ------------------------------------------------------------ independencia e historial


async def names(db: OdeemContext, migrations: Iterable[Migration], **options: Any) -> list[str]:
    return [a.id for a in await migrate(migrations, using=db, **options)]


def add(id: str, *requires: str) -> Migration:
    return Migration(id, AddField("products", f"f{id}", 0), requires=requires)


async def test_apply_and_revert_one_alone(db: OdeemContext) -> None:
    await seed(db, 1)
    migrations = [add("1"), add("2"), add("3", "1"), add("4", "3")]
    assert await names(db, migrations, only=["2"]) == ["2"]
    assert await products(db) == [{"_id": 0, "price": 0, "f2": 0}]
    assert await names(db, migrations, only=["3"]) == ["1", "3"]
    # Reverting does not depend on the order of application, only on who needs it.
    with pytest.raises(MigrationOrderError, match="revert first 3"):
        await revert(migrations, "1", confirm=["1"], using=db)
    await revert(migrations, "2", confirm=["2"], using=db)
    assert await products(db) == [{"_id": 0, "price": 0, "f1": 0, "f3": 0}]
    with pytest.raises(MigrationOrderError, match="not applied"):
        await revert(migrations, "2", confirm=["2"], using=db)
    assert await names(db, migrations) == ["2", "4"]


async def test_revert_when_the_file_that_requires_it_is_gone(db: OdeemContext) -> None:
    migrations = [add("1"), add("2", "1")]
    await names(db, migrations)
    with pytest.raises(MigrationOrderError, match="revert first 2"):
        await revert(migrations[:1], "1", confirm=["1"], using=db)
    await revert(migrations, "2", confirm=["2"], using=db)
    await revert(migrations[:1], "1", confirm=["1"], using=db)


async def test_dependencies_that_were_edited(db: OdeemContext) -> None:
    """What counts is what was accepted last, although its file is gone later."""
    await names(db, [add("1"), add("2"), add("3", "1")])
    edited = [add("1"), add("2", "1"), add("3")]
    await names(db, edited, accept_edits=["2", "3"])
    with pytest.raises(MigrationOrderError, match="revert first 2$"):
        await revert([add("1")], "1", confirm=["1"], using=db)


async def test_history_without_dependencies(db: OdeemContext) -> None:
    """An older version did not keep them. Not knowing is not the same as having none."""
    migrations = [add("1"), add("2", "1")]
    await names(db, migrations)
    await db.database[runner.HISTORY].update_one({"_id": "2"}, {"$unset": {"requires": ""}})
    with pytest.raises(ChangedMigrationError, match="what 2 require"):
        await revert(migrations[:1], "1", confirm=["1"], using=db)
    with pytest.raises(ChangedMigrationError, match="2: .*older version"):
        await migrate(migrations, using=db)
    assert await names(db, migrations, accept_edits=["2"]) == []
    with pytest.raises(MigrationOrderError, match="revert first 2"):
        await revert(migrations[:1], "1", confirm=["1"], using=db)


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_failing_to_count_does_not_undo_what_is_done(
    db: OdeemContext, error: type[BaseException]
) -> None:
    applied = 0

    async def apply(_: Any) -> None:
        nonlocal applied
        applied += 1

    async def pending(_: Any) -> int:
        nonlocal calls
        calls += 1
        if calls == 3:  # Before, right after, and once everything is recorded.
            raise error
        return 1 - applied

    for going_back in (False, True):
        calls = applied = 0
        run = Run(apply, pending, destructive=False)
        migration = Migration("0001", run, down=[run])
        try:
            if going_back:
                result = await revert([migration], "0001", using=db)
            else:
                [result] = await migrate([migration], using=db)
        except asyncio.CancelledError:
            assert error is asyncio.CancelledError
        else:
            assert error is RuntimeError and (result.changed, result.left) == ((1,), None)
        assert applied == 1
        [status] = (await inspect_migrations([migration], using=db)).migrations
        assert status.state == ("pending" if going_back else "applied")


async def test_tells_what_is_pending_again(db: OdeemContext) -> None:
    """The old code still runs, and adds a document after the step that would change it."""
    await seed(db)

    async def old_code(database: Any) -> None:
        await database["products"].insert_one({"_id": 99, "price": 1})

    async def once(database: Any) -> int:
        return 1 - int(await database["products"].count_documents({"_id": 99}))

    migration = Migration("0001", CENTS, Run(old_code, once, destructive=False))
    [result] = await migrate([migration], using=db)
    assert (result.changed, result.left) == ((25, 1), (1, 0))


async def test_requires_sets_the_order(db: OdeemContext) -> None:
    assert await names(db, [add("1", "2"), add("2")]) == ["2", "1"]
    with pytest.raises(InvalidMigrationError, match="requires itself"):
        await migrate([add("1", "2"), add("2", "1")], using=db)
    with pytest.raises(InvalidMigrationError, match="same id"):
        await migrate([add("1"), add("1")], using=db)
    with pytest.raises(InvalidMigrationError, match="no migration 9"):
        await migrate([add("1")], only=["9"], using=db)
    with pytest.raises(MigrationOrderError, match="9: required"):
        await migrate([add("5", "9")], using=db)
    # An old file can be deleted once it has been applied.
    assert await names(db, [add("3", "2")]) == ["3"]
    assert (await inspect_migrations([add("3", "2")], using=db)).unknown == ("2", "1")


async def test_revert_continues_after_stopping(db: OdeemContext) -> None:
    await seed(db)
    failing = True

    def back(document: dict[str, Any]) -> dict[str, Any]:
        if failing and document["_id"] == 15:
            raise RuntimeError("boom")
        return {"price": document["price"] / 100}

    down = Transform("products", {"price": {"$type": "int"}}, ["price"], back, batch=10)
    up = Update("products", {"price": {"$type": "double"}}, {"price": {"$toInt": "$price"}})
    await db.database["products"].update_many({}, [{"$set": {"price": {"$toDouble": "$price"}}}])
    migrations = [Migration("0001", up, down=[down])]
    await migrate(migrations, using=db)
    with pytest.raises(RuntimeError):
        await revert(migrations, "0001", using=db)
    [status] = (await inspect_migrations(migrations, count=True, using=db)).pending
    assert (status.state, status.counts) == ("reverting", (15,))
    with pytest.raises(MigrationOrderError, match="finish reverting"):
        await migrate(migrations, using=db)
    failing = False
    assert (await revert(migrations, "0001", using=db)).changed == (15,)
    assert [p["price"] for p in await products(db)] == [i / 100 for i in range(25)]


async def test_irreversible(db: OdeemContext) -> None:
    await migrate([Migration("0001", CENTS)], using=db)
    with pytest.raises(IrreversibleMigrationError):
        await revert([Migration("0001", CENTS)], "0001", using=db)


@pytest.mark.parametrize(
    "edited",
    [
        Migration("0001", CENTS, CENTS),
        Migration("0001", CENTS, requires=["0000"]),
        Migration("0001", CENTS, down=[DropField("products", "price_cents")]),
    ],
)
async def test_an_edit_needs_to_be_accepted(db: OdeemContext, edited: Migration) -> None:
    await seed(db)
    original = Migration("0001", CENTS)
    before = Migration("0000", AddField("products", "other", 1))
    await migrate([before, original], using=db)
    with pytest.raises(ChangedMigrationError, match="0001"):
        await migrate([before, edited], using=db)
    assert [s.edited for s in (await inspect_migrations([edited], using=db)).migrations] == [True]
    # Accepting it records it, and does not run it again.
    assert await migrate([before, edited], accept_edits=["0001"], using=db) == ()
    assert await migrate([before, edited], using=db) == ()
    with pytest.raises(ChangedMigrationError):
        await migrate([before, original], using=db)


async def test_an_edit_of_a_started_one(db: OdeemContext) -> None:
    """The first step is done. Another one under the same id could not know it."""
    await seed(db)

    def fails(document: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("boom")

    stock = AddField("products", "stock", 1)
    down = [DropField("products", "stock")]
    with pytest.raises(RuntimeError):
        await migrate([Migration("0001", stock, transform(fails), down=down)], using=db)
    stored = await products(db)
    edited = Migration("0001", CENTS, down=[*down, *down])
    with pytest.raises(ChangedMigrationError):
        await migrate([edited], using=db)
    with pytest.raises(ChangedMigrationError):
        await revert([edited], "0001", confirm=["0001"], using=db)
    assert await products(db) == stored
    # Others can still be applied.
    other = Migration("0002", AddField("products", "other", 1))
    assert len(await migrate([edited, other], only=["0002"], using=db)) == 1
    [result] = await migrate([edited, other], accept_edits=["0001"], using=db)
    assert result.changed == (25,)
    await revert([edited, other], "0001", confirm=["0001"], using=db)
    assert [s.state for s in (await inspect_migrations([edited], using=db)).migrations] == [
        "pending"
    ]


# ------------------------------------------------------------------- revision and crashes


class Product(Model, collection="products"):
    id: Attr[int]
    price: Attr[int]
    version: Attr[Annotated[int, Revision()]] = default(0)


@pytest.mark.parametrize(
    "step",
    [
        AddField("products", "stock", 1, revision="version"),
        Update(
            "products", {"price": {"$lt": 100}}, {"price": {"$add": ["$price", 100]}}, "version"
        ),
        Transform("products", NO_CENTS, ["price", "price_cents"], to_cents, revision="version"),
        Rename("products", "old", "new", revision="version"),
        DropField("products", "old", revision="version"),
    ],
    ids=lambda step: type(step).__name__,
)
@pytest.mark.parametrize("stored", [{}, {"version": 4}], ids=["without", "with"])
async def test_what_was_read_before_cannot_be_saved(
    db: OdeemContext, step: Any, stored: dict[str, Any]
) -> None:
    await db.database["products"].insert_one({"_id": 1, "price": 1, "old": 1, **stored})
    async with db:
        product = await Product.find().one()
        product.price = 2
        await migrate([Migration("0001", step)], confirm=["0001"])
        migrated = await products(db)
        assert migrated[0]["version"] == stored.get("version", 0) + 1
        with pytest.raises(StaleDocumentError):
            await product.save()
        assert await products(db) == migrated
        await migrate([Migration("0001", step)], confirm=["0001"])
        assert await products(db) == migrated


class Crash(Exception):
    pass


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("going_back", [False, True], ids=["up", "down"])
async def test_crash_at_every_write(
    db: OdeemContext, monkeypatch: pytest.MonkeyPatch, after: bool, going_back: bool
) -> None:
    """The process dies before or after each write, also those of the lock and the history."""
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

    for name in ("update_one", "update_many", "bulk_write", "delete_one", "find_one_and_update"):
        monkeypatch.setattr(AsyncCollection, name, crashing(getattr(AsyncCollection, name)))

    migration = Migration(
        "0001",
        AddField("products", "stock", 1, revision="version"),
        Update("products", NO_CENTS, {"price_cents": {"$multiply": ["$price", 100]}}, "version"),
        Transform("products", {"name": None}, ["name"], lambda _: {"name": "x"}, 2, "version"),
        Rename("products", "price", "amount", revision="version"),
        down=[
            Rename("products", "amount", "price", revision="version"),
            DropField("products", "name", revision="version"),
            DropField("products", "price_cents", revision="version"),
            DropField("products", "stock", revision="version"),
        ],
    )

    async def run() -> None:
        if going_back:
            await revert([migration], "0001", confirm=["0001"], using=db)
        else:
            await migrate([migration], using=db)

    def original(version: int) -> list[dict[str, Any]]:
        return [{"_id": i, "price": i, "version": version} for i in range(5)]

    migrated = [
        {"_id": i, "amount": i, "price_cents": i * 100, "stock": 1, "name": "x", "version": 4}
        for i in range(5)
    ]
    goal = original(8) if going_back else migrated
    crashes = 0
    for crash_at in range(50):
        writes, limit = 0, -1
        for name in ("products", runner.HISTORY, runner.LOCK):
            await db.database[name].delete_many({})
        await db.database["products"].insert_many(original(0))
        if going_back:
            await migrate([migration], using=db)
        writes, limit = 0, crash_at
        try:
            await run()
        except Crash:
            crashes += 1
        else:
            break
        limit = -1
        entry = await db.database[runner.HISTORY].find_one({"_id": "0001"})
        finished = entry is None if going_back else entry is not None and "finished_at" in entry
        if finished:
            assert await products(db) == goal
        await expire(db)
        if not finished:
            await run()
        # Each step raised the revision once, whatever was repeated.
        assert await products(db) == goal
        [status] = (await inspect_migrations([migration], using=db)).migrations
        assert status.state == ("pending" if going_back else "applied")
    assert crashes >= 8


async def test_another_writer_finishes_a_document_first(
    db: OdeemContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(db)
    probe = steps._any

    async def meanwhile(*arguments: Any) -> bool:
        found = await probe(*arguments)
        await db.database["products"].update_one({"_id": 3}, {"$set": {"price_cents": 7}})
        return found

    monkeypatch.setattr(steps, "_any", meanwhile)
    [result] = await migrate([Migration("0001", CENTS)], using=db)
    assert result.changed == (24,)
    assert (await products(db))[3]["price_cents"] == 7


# --------------------------------------------------------------------------------- bloqueo


async def test_one_process_at_a_time(anywhere: OdeemContext) -> None:
    await seed(anywhere)
    results = await asyncio.gather(
        *(migrate([Migration("0001", transform())], using=anywhere) for _ in range(5)),
        return_exceptions=True,
    )
    done = [r for r in results if not isinstance(r, BaseException)]
    assert all(isinstance(r, MigrationLockedError) for r in results if r not in done)
    assert sum(len(r) for r in done) == 1
    await assert_migrated(anywhere)
    [lock] = await anywhere.database[runner.LOCK].find().to_list()
    assert "owner" not in lock


async def test_expired_lock_is_taken(db: OdeemContext) -> None:
    async with db:
        await runner._acquire(runner.Scope(db, None))
        with pytest.raises(MigrationLockedError):
            await migrate([Migration("0001", CENTS)])
        # Expire it by hand: waiting for it would depend on how fast the machine is.
        await db.database[runner.LOCK].update_one(
            {}, [{"$set": {"expires_at": {"$subtract": ["$$NOW", 1]}}}]
        )
        assert await names(db, [Migration("0001", CENTS)]) == ["0001"]


async def expire(db: OdeemContext) -> None:
    await db.database[runner.LOCK].update_one(
        {}, [{"$set": {"expires_at": {"$subtract": ["$$NOW", 1]}}}]
    )


async def test_only_one_takes_an_expired_lock(db: OdeemContext) -> None:
    async with db:
        scope = runner.Scope(db, None)
        first = await runner._acquire(scope)
        await expire(db)
        results = await asyncio.gather(
            *(runner._acquire(scope) for _ in range(8)), return_exceptions=True
        )
    [second] = [r for r in results if not isinstance(r, BaseException)]
    assert second.token == first.token + 1


async def test_the_history_refuses_who_lost_the_lock(db: OdeemContext) -> None:
    await seed(db)
    migration = Migration("0001", CENTS, down=[DropField("products", "price_cents")])
    async with db:
        scope = runner.Scope(db, None)
        old = await runner._acquire(scope)
        await expire(db)
        await migrate([migration])
        history = await db.database[runner.HISTORY].find().to_list()
        with pytest.raises(MigrationLockedError, match="lost"):
            await runner._with_heartbeat(scope, old, runner._apply(scope, migration))
        assert await db.database[runner.HISTORY].find().to_list() == history


async def test_a_stalled_process_does_not_write(
    db: OdeemContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A function that blocks also stops the heartbeat, so nobody else can notice."""
    await seed(db)

    def slow(document: dict[str, Any]) -> dict[str, Any]:
        if document["_id"] == 0:
            time.sleep(1.1)
        return to_cents(document)

    monkeypatch.setattr(runner, "_LEASE", 1)
    with pytest.raises(MigrationLockedError, match="lost"):
        await migrate([Migration("0001", transform(slow))], using=db)
    assert await db.database["products"].count_documents(NO_CENTS) == 25


async def test_lock_is_renewed_and_its_loss_stops(
    db: OdeemContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "_LEASE", 2)
    lock = db.database[runner.LOCK]

    async def long_work() -> str:
        await asyncio.sleep(2.5)  # Longer than it lasts if not renewed.
        with pytest.raises(MigrationLockedError):
            await runner._acquire(scope)
        await lock.update_one({}, {"$set": {"owner": "other"}})
        await asyncio.sleep(5)
        return "not reached"

    async with db:
        scope = runner.Scope(db, None)
        lease = await runner._acquire(scope)
        with pytest.raises(MigrationLockedError, match="lost"):
            await runner._with_heartbeat(scope, lease, long_work())


# --------------------------------------------------------------------------------- indexes


class Account(Model, collection="accounts"):
    id: Attr[int]
    email: Attr[str]
    city: Attr[str]

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        return (Index(cls.email.asc(), name="email", unique=True), Index(cls.city.asc()))


async def test_create_missing_indexes(db: OdeemContext) -> None:
    await db.database["accounts"].create_index("other")
    async with db:
        assert await create_indexes(await Account.inspect_indexes()) == ("email", "city_1")
        plan = await Account.inspect_indexes()
        assert plan.satisfied and len(plan.additional) == 1
        # As if it had stopped after the first one.
        await db.database["accounts"].drop_index("city_1")
        assert await create_indexes(await Account.inspect_indexes()) == ("city_1",)
        plan = await Account.inspect_indexes()
        assert await create_indexes(plan) == ()


async def test_duplicates_do_not_show_the_value(db: OdeemContext) -> None:
    await db.database["accounts"].insert_many([{"email": "secret@x"}, {"email": "secret@x"}])
    async with db:
        with pytest.raises(DuplicateValuesError, match="accounts: .* email") as caught:
            await create_indexes(await Account.inspect_indexes())
        assert "secret" not in str(caught.value) and caught.value.__suppress_context__
        assert len((await Account.inspect_indexes()).missing) == 2


async def test_replace_a_different_index(db: OdeemContext) -> None:
    await db.database["accounts"].create_index("email", name="email")
    async with db:
        with pytest.raises(IndexConflictError, match="email"):
            await create_indexes(await Account.inspect_indexes())
        assert len((await Account.inspect_indexes()).missing) == 1

        wrong = Migration("0001", DropIndex("accounts", "email", [("city", 1)]))
        with pytest.raises(IndexConflictError, match="other keys"):
            await migrate([wrong], confirm=["0001"])
        right = Migration("0001", DropIndex("accounts", "email", [("email", 1)]))
        [applied] = await migrate([right], confirm=["0001"], accept_edits=["0001"])
        assert applied.changed == (1,)
        assert await create_indexes(await Account.inspect_indexes()) == ("email", "city_1")


async def test_nothing_to_do_is_one_read(db: OdeemContext) -> None:
    from pymongo import AsyncMongoClient

    class Commands(CommandListener):
        seen: list[str] = []

        def started(self, event: Any) -> None:
            self.seen.append(event.command_name)

        def succeeded(self, event: Any) -> None: ...

        def failed(self, event: Any) -> None: ...

    await migrate([Migration("0001", CENTS)], using=db)
    host, port = await db.database.client.address or ("", 0)
    async with AsyncMongoClient(
        host, port, directConnection=True, event_listeners=[Commands()]
    ) as client:
        await migrate([Migration("0001", CENTS)], using=OdeemContext(client[db.database.name]))
    assert [name for name in Commands.seen if name != "endSessions"] == ["find"]
