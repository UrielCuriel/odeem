"""One identity per responsibility: does MongoDB hold the line when the program is wrong?

The roles are created here, by the administrator, as a person would do it. Odeem never does.

    ODEEM_AUTH_ADMIN='mongodb://root:root@127.0.0.1:27217/?directConnection=true' \
        uv run python research/authorization/identities.py

The server needs `--setParameter ttlMonitorSleepSecs=1`, so that section 3 does not wait a minute.
"""

import asyncio
import os
import timeit
from collections import defaultdict
from collections.abc import Awaitable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from odeem import Attr, Index, Model, OdeemContext, default, transaction
from odeem_migrations import (
    AddField,
    DropIndex,
    Migration,
    create_indexes,
    inspect_migrations,
    migrate,
)
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from pymongo.monitoring import (
    CommandFailedEvent,
    CommandListener,
    CommandStartedEvent,
    CommandSucceededEvent,
)

DATABASE = "odeem_identities"
URI = os.environ["ODEEM_AUTH_ADMIN"]
admin: AsyncMongoClient[Any] = AsyncMongoClient(URI)
opened: list[AsyncMongoClient[Any]] = [admin]

READ, INSERT, UPDATE, DELETE = "find", "insert", "update", "remove"
RUNTIME = {
    "products": {READ, INSERT, UPDATE},
    "audit_log": {READ, INSERT},
    "reports": {READ},
    "payments": {READ, INSERT, UPDATE},
}
REPORTING = {"products": {READ}, "reports": {READ}, "payments": {READ}}


class Product(Model, collection="products"):
    id: Attr[str]
    stock: Attr[int] = default(0)

    @classmethod
    def indexes(cls) -> tuple[Index, ...]:
        return (Index(cls.stock.asc()),)


class AuditLog(Model, collection="audit_log"):
    id: Attr[str]
    what: Attr[str] = default("")


async def identity(name: str, access: Mapping[str, set[str]], *built_in: Any) -> OdeemContext:
    for command in ("dropUser", "dropRole"):
        try:
            await admin.admin.command(command, name)
        except PyMongoError:
            pass
    privileges = [
        {"resource": {"db": DATABASE, "collection": collection}, "actions": sorted(actions)}
        for collection, actions in access.items()
    ]
    await admin.admin.command("createRole", name, privileges=privileges, roles=list(built_in))
    await admin.admin.command("createUser", name, pwd="pw", roles=[name])
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        URI, username=name, password="pw", authSource="admin"
    )
    opened.append(client)
    return OdeemContext(client[DATABASE])


async def outcome(call: Awaitable[Any]) -> str:
    try:
        await call
    except Exception as error:  # noqa: BLE001 - the error is what is being looked at
        code = getattr(error, "code", None)
        return "rejected by MongoDB" if code == 13 else f"{type(error).__name__} (code {code})"
    return "ALLOWED"


async def ask(context: OdeemContext, collection: str) -> set[str]:
    """What the server allows, by trying it with PyMongo and leaving nothing changed.

    The filters match no document, and the insertion is in a transaction that is aborted.
    """
    target, nothing = context.database[collection], {"_id": {"$in": []}}

    async def insert() -> None:
        async with context.database.client.start_session() as session:
            await session.start_transaction()
            await target.insert_one({}, session=session)
            await session.abort_transaction()

    calls = {
        READ: target.find_one(nothing),
        INSERT: insert(),
        UPDATE: target.update_one(nothing, {"$set": {"x": 1}}),
        DELETE: target.delete_one(nothing),
    }
    return {action for action, call in calls.items() if await outcome(call) == "ALLOWED"}


class Recorder(CommandListener):
    def __init__(self) -> None:
        self.seen: defaultdict[str, set[str]] = defaultdict(set)

    def started(self, event: CommandStartedEvent) -> None:
        name, command = event.command_name, event.command
        found = {
            "find": {READ}, "aggregate": {READ}, "count": {READ}, "insert": {INSERT},
            "update": {UPDATE}, "delete": {DELETE}, "findAndModify": {READ, UPDATE},
            "listIndexes": {"listIndexes"}, "createIndexes": {"createIndex"},
            "dropIndexes": {"dropIndex"}, "listCollections": {"listCollections"},
        }.get(name)  # fmt: skip
        if found is None:
            return
        whole = name == "listCollections"
        upsert = command.get("upsert") or any(u.get("upsert") for u in command.get("updates", ()))
        self.seen["" if whole else command[name]] |= found | ({INSERT} if upsert else set())

    def succeeded(self, event: CommandSucceededEvent) -> None: ...
    def failed(self, event: CommandFailedEvent) -> None: ...


async def reset() -> None:
    await admin.drop_database(DATABASE)
    db = admin[DATABASE]
    old = datetime.now(UTC) - timedelta(days=1)
    await db.products.insert_many([{"_id": str(i), "stock": i} for i in range(10)])
    await db.audit_log.insert_one({"_id": "first", "what": "original", "at": old})
    await db.payments.insert_one({"_id": "p", "amount": 1})
    await db.reports.insert_one({"_id": "r"})


async def main() -> None:
    await reset()
    runtime = await identity("i_runtime", RUNTIME)
    reporting = await identity("i_reporting", REPORTING)

    print("# 1. The table of models, tried with PyMongo directly, without Odeem")
    for name, context, expected in (
        ("runtime", runtime, RUNTIME),
        ("reporting", reporting, REPORTING),
    ):
        for collection in RUNTIME:
            real = await ask(context, collection)
            verdict = "as expected" if real == expected.get(collection, set()) else "DIFFERENT"
            print(f"{name:11}{collection:11}{'+'.join(sorted(real)) or 'nothing':21}{verdict}")

    print("\n# 2. An append-only log, in the same transaction as the change it records")
    async with runtime, transaction():
        await Product.update().where(Product.id.eq("1")).set(Product.stock, 0).one()
        await AuditLog.insert(AuditLog(id="second", what="stock of 1"))
    print("documents in the log:", await admin[DATABASE].audit_log.count_documents({}))
    async with runtime:
        first = AuditLog.id.eq("first")
        print("update through Odeem:", await outcome(
            AuditLog.update().where(first).set(AuditLog.what, "x").one()))  # fmt: skip
        print("delete through Odeem:", await outcome(AuditLog.delete().where(first).many()))
    write_all = await identity("i_write_all", {}, {"role": "readWrite", "db": DATABASE})
    attacks = {
        "update": lambda log: log.update_one({"_id": "first"}, {"$set": {"what": "x"}}),
        "replace": lambda log: log.replace_one({"_id": "first"}, {"what": "x"}),
        "$merge over it": lambda log: log.aggregate(
            [{"$set": {"what": "x"}}, {"$merge": {"into": "audit_log"}}]
        ),
        "delete": lambda log: log.delete_one({"_id": "first"}),
        "expire with a TTL index": lambda log: log.create_index("at", expireAfterSeconds=0),
        "rename": lambda log: log.rename("gone"),
        "drop": lambda log: log.drop(),
    }
    for label, attack in attacks.items():
        results = []
        for context in (runtime, write_all):
            await reset()
            results.append(await outcome(attack(context.database.audit_log)))
        print(f"{label:26} declared access: {results[0]:22} readWrite: {results[1]}")

    print("\n# 3. Is `remove` the only way to delete? A user with find, insert and createIndex")
    await reset()
    sneaky = await identity("i_sneaky", {"audit_log": {READ, INSERT, "createIndex"}})
    print("delete:", await outcome(sneaky.database.audit_log.delete_one({"_id": "first"})))
    await sneaky.database.audit_log.create_index("at", expireAfterSeconds=0)
    for _ in range(20):
        await asyncio.sleep(0.5)
        if not (left := await admin[DATABASE].audit_log.count_documents({})):
            break
    print("documents left after a TTL index:", left)

    print("\n# 4. Identities stay apart, and never change inside a transaction")

    async def who(context: OdeemContext) -> str:
        async with context:
            await asyncio.sleep(0)
            status = await context.database.command("connectionStatus")
            await outcome(Product.find().count())
            return str(status["authInfo"]["authenticatedUsers"][0]["user"])

    names = await asyncio.gather(*(who(c) for c in [runtime, reporting] * 20))
    print("40 tasks at once, mixed up:", names != ["i_runtime", "i_reporting"] * 20)
    async with runtime:
        print("using= another identity:", await outcome(Product.find().count(using=reporting)))
        try:
            async with transaction():
                async with reporting:
                    print("switched")
        except Exception as error:  # noqa: BLE001
            print("another identity in a transaction:", type(error).__name__)
        async with reporting:
            stock = Product.update().where(Product.id.eq("1")).set(Product.stock, 5)
            print("write from reporting, nested in runtime:", await outcome(stock.one()))

    print("\n# 5. A client without credentials on a server that asks for them")
    anonymous: AsyncMongoClient[Any] = AsyncMongoClient(URI.replace("root:root@", ""))
    opened.append(anonymous)
    status = await anonymous.admin.command("connectionStatus", showPrivileges=True)
    print("users:", status["authInfo"]["authenticatedUsers"], end=" ")
    print("| find:", await outcome(anonymous[DATABASE].products.find_one()))

    print("\n# 6. What the deployment identities use")
    recorder = Recorder()
    recording: AsyncMongoClient[Any] = AsyncMongoClient(URI, event_listeners=[recorder])
    opened.append(recording)
    migration = Migration("0001_colour", AddField("products", "colour", "none"))
    dropping = Migration("0002_index", DropIndex("products", "stock_1", [("stock", 1)]))

    async def index(context: OdeemContext) -> None:
        async with context:
            await create_indexes(await Product.inspect_indexes())

    async def deploy(context: OdeemContext) -> None:
        async with context:
            await migrate([migration, dropping], confirm=["0002_index"])

    async def look(context: OdeemContext) -> None:
        async with context:
            await inspect_migrations([migration, dropping])

    for label, work in {
        "create_indexes()": index, "migrate()": deploy, "inspect_migrations()": look,
    }.items():  # fmt: skip
        if work is index:
            await reset()
        recorder.seen.clear()
        await work(OdeemContext(recording[DATABASE]))
        needs = {collection: set(actions) for collection, actions in recorder.seen.items()}
        # The same work again, with a user that has exactly that.
        await reset()
        if work is not index:
            await index(OdeemContext(admin[DATABASE]))
        exact = await outcome(work(await identity("i_deploy", needs)))
        print(label, "| with exactly this:", exact)
        for collection, actions in sorted(needs.items()):
            print("   ", collection or "(whole database)", "+".join(sorted(actions)))

    print("\n# 7. Cost of comparing with the declaration before each operation")
    declared = frozenset({(Product, "read"), (AuditLog, "insert")})
    names_: dict[str, Any] = {"declared": declared, "Product": Product, "nothing": None}
    for label, code in {
        "nothing declared": "nothing is not None",
        "declared": "declared is not None and (Product, 'read') in declared",
    }.items():
        times = 1_000_000
        print(label, f"{timeit.timeit(code, globals=names_, number=times) / times * 1e9:.0f} ns")

    for client in opened:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
