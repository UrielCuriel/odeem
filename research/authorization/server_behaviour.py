"""What MongoDB and PyMongo do around privileges, seen from Odeem. Prints one section per question.

    ODEEM_AUTH_ADMIN='mongodb://root:root@127.0.0.1:27217/?directConnection=true' \
    ODEEM_NO_AUTH='mongodb://127.0.0.1:27218/' \
        uv run python research/authorization/server_behaviour.py
"""

import asyncio
import os
import statistics
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

import bson
from odeem import Attr, Contract, Model, OdeemContext, default
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

DATABASE = "odeem_authz2"
URI = os.environ["ODEEM_AUTH_ADMIN"]
admin: AsyncMongoClient[Any] = AsyncMongoClient(URI)
opened: list[AsyncMongoClient[Any]] = [admin]


class Patient(Model, collection="patients"):
    id: Attr[str]
    name: Attr[str] = default("")
    ward: Attr[int] = default(0)
    card: Attr[str | None] = default(None)


class PatientView(Model, collection="patients_view"):
    id: Attr[str]
    name: Attr[str] = default("")
    ward: Attr[int] = default(0)
    card: Attr[str | None] = default(None)


class Name(Contract[Patient]):
    name: Attr[str]


async def user(name: str, privileges: Iterable[tuple[str, list[str]]], *built_in: Any) -> Any:
    for command in ("dropUser", "dropRole"):
        try:
            await admin.admin.command(command, name)
        except PyMongoError:
            pass
    rules = [{"resource": {"db": DATABASE, "collection": c}, "actions": a} for c, a in privileges]
    await admin.admin.command("createRole", name, privileges=rules, roles=list(built_in))
    await admin.admin.command("createUser", name, pwd="pw", roles=[name])
    return connect(name)


def connect(name: str) -> AsyncMongoClient[Any]:
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        URI, username=name, password="pw", authSource="admin"
    )
    opened.append(client)
    return client


async def outcome(call: Awaitable[Any]) -> str:
    try:
        return f"ok: {await call!r}"
    except Exception as error:  # noqa: BLE001 - the error is what is being looked at
        return f"{type(error).__name__} (code {getattr(error, 'code', None)}): {error}"


async def timed(call: Callable[[], Awaitable[Any]], times: int = 300) -> str:
    samples = []
    for _ in range(times):
        start = time.perf_counter()
        await call()
        samples.append((time.perf_counter() - start) * 1e6)
    return f"median {statistics.median(samples):.0f} us"


def allows(granted: list[Mapping[str, Any]], database: str, collection: str, action: str) -> bool:
    """The rule a preflight would need. Compared below with what the server really does."""
    for privilege in granted:
        resource = privilege["resource"]
        if action not in privilege["actions"] and "anyAction" not in privilege["actions"]:
            continue
        if resource.get("anyResource"):
            return True
        if "db" not in resource:
            continue
        if resource["db"] in ("", database) and resource["collection"] in ("", collection):
            return True
    return False


async def privileges_of(client: AsyncMongoClient[Any]) -> dict[str, Any]:
    status = await client.admin.command("connectionStatus", showPrivileges=True)
    return dict(status["authInfo"])


async def main() -> None:
    db = admin[DATABASE]
    await admin.drop_database(DATABASE)
    await db.patients.insert_many(
        [{"_id": str(i), "name": f"n{i}", "ward": i % 50, "card": f"c{i}"} for i in range(5000)]
    )
    await db.patients.create_index("ward")

    print("\n# 1. Does the error of the server repeat the values of the query?")
    writer = await user("p_writer", [("patients", ["insert", "update"])])
    reader = await user("p_reader", [("patients", ["find"])])
    condition = Patient.card.eq("4111-SECRET")
    new = Patient(id="x", card="4111-SECRET")
    as_writer, as_reader = OdeemContext(writer[DATABASE]), OdeemContext(reader[DATABASE])
    for label, call in {
        "find": Patient.find().where(condition).to_list(using=as_writer),
        "count": Patient.find().where(condition).count(using=as_writer),
        "find and update": Patient.update()
        .where(condition)
        .set(Patient.ward, 1)
        .one_and_return("after", using=as_writer),
        "delete": Patient.delete().where(condition).one(using=as_writer),
        "update": Patient.update().where(condition).set(Patient.ward, 1).one(using=as_reader),
        "insert": Patient.insert(new, using=as_reader),
        "insert_many": Patient.insert_many([new], using=as_reader),
    }.items():
        text = await outcome(call)
        print(f"{label:16}", "shows the value" if "SECRET" in text else "does not", "|", text[:110])

    print("\n# 2. Can someone who may update but not find learn stored values?")
    async with OdeemContext(writer[DATABASE]):
        for guess in ("c6", "c7"):
            condition = (Patient.id.eq("7"), Patient.card.eq(guess))
            print(guess, await Patient.update().where(*condition).set(Patient.ward, 7).one())

    print("\n# 3. When does a change of role reach an open connection?")
    async with OdeemContext(reader[DATABASE]):
        print("before", (await outcome(Patient.find().count()))[:20])
        await admin.admin.command(
            "revokePrivilegesFromRole", "p_reader",
            privileges=[{"resource": {"db": DATABASE, "collection": "patients"},
                         "actions": ["find"]}],
        )  # fmt: skip
        print("just after revoking", (await outcome(Patient.find().count()))[:30])
        await admin.admin.command(
            "grantPrivilegesToRole", "p_reader",
            privileges=[{"resource": {"db": DATABASE, "collection": "patients"},
                         "actions": ["find"]}],
        )  # fmt: skip
        print("just after granting", (await outcome(Patient.find().count()))[:30])

    print("\n# 4. Does the predicted answer match the server? Built-in and custom roles")
    cases: dict[str, tuple[list[tuple[str, list[str]]], list[Any]]] = {
        "read": ([], [{"role": "read", "db": DATABASE}]),
        "readWrite": ([], [{"role": "readWrite", "db": DATABASE}]),
        "read on another database": ([], [{"role": "read", "db": "other"}]),
        "readAnyDatabase": ([], ["readAnyDatabase"]),
        "readWriteAnyDatabase": ([], ["readWriteAnyDatabase"]),
        "dbAdmin": ([], [{"role": "dbAdmin", "db": DATABASE}]),
        "dbOwner": ([], [{"role": "dbOwner", "db": DATABASE}]),
        "root": ([], ["root"]),
        "find on another collection": ([("other", ["find"])], []),
        "find + listCollections on one": ([("patients", ["find", "listCollections"])], []),
    }
    needs: dict[str, tuple[set[str], set[str], Callable[[], Awaitable[Any]]]] = {
        "find": ({"find"}, set(), lambda: Patient.find().limit(1).to_list()),
        "insert": ({"insert"}, set(), lambda: Patient.insert(Patient(id=str(time.time_ns())))),
        "delete": ({"remove"}, set(), lambda: Patient.delete().where(Patient.id.eq("no")).one()),
        "inspect_indexes": ({"listIndexes"}, {"listCollections"}, Patient.inspect_indexes),
    }
    wrong = 0
    for label, (rules, built_in) in cases.items():
        client = await user("p_case", rules, *built_in)
        granted = (await privileges_of(client))["authenticatedUserPrivileges"]
        line = []
        async with OdeemContext(client[DATABASE]):
            for operation, (on_collection, on_database, call) in needs.items():
                predicted = all(allows(granted, DATABASE, "patients", a) for a in on_collection)
                predicted &= all(allows(granted, DATABASE, "", a) for a in on_database)
                real = (await outcome(call())).startswith("ok")
                wrong += predicted != real
                line.append(
                    f"{operation}={'yes' if real else 'no'}{'' if predicted == real else '!'}"
                )
        size = len(bson.encode({"p": granted}))
        print(f"{label:32}{'  '.join(line)}  ({len(granted)} privileges, {size} bytes)")
    print("wrong predictions:", wrong)

    print("\n# 5. What does connectionStatus cost?")
    limited = await user("p_limited", [("patients", ["find"])])
    command = limited.admin.command
    await limited.admin.command("ping")
    print("ping", await timed(lambda: command("ping")))
    print("connectionStatus, one privilege", await timed(
        lambda: command("connectionStatus", showPrivileges=True)))  # fmt: skip
    wide = await user("p_wide", [(f"c{i}", ["find", "insert", "update"]) for i in range(200)])
    await wide.admin.command("ping")
    print("connectionStatus, 200 collections", await timed(
        lambda: wide.admin.command("connectionStatus", showPrivileges=True)))  # fmt: skip
    print("connectionStatus, root", await timed(
        lambda: admin.admin.command("connectionStatus", showPrivileges=True)))  # fmt: skip
    async with OdeemContext(limited[DATABASE]):
        one = Patient.find().where(Patient.id.eq("7"))
        print("find one by _id through Odeem", await timed(one.one))

    print("\n# 6. And on a server without access control?")
    if "ODEEM_NO_AUTH" in os.environ:
        free: AsyncMongoClient[Any] = AsyncMongoClient(os.environ["ODEEM_NO_AUTH"])
        opened.append(free)
        print(await privileges_of(free), "- find:", (await outcome(free.a.b.find_one()))[:8])

    print("\n# 7. What does a client per identity cost?")

    async def new_client() -> None:
        fresh: AsyncMongoClient[Any] = AsyncMongoClient(
            URI, username="p_limited", password="pw", authSource="admin"
        )
        await fresh[DATABASE].patients.find_one({"_id": "7"})
        await fresh.close()

    print("connect, authenticate, find one and close", await timed(new_client, 30))
    print("find one on an open client", await timed(
        lambda: limited[DATABASE].patients.find_one({"_id": "7"})))  # fmt: skip
    before = (await admin.admin.command("serverStatus"))["connections"]["current"]
    many = [connect("p_limited") for _ in range(20)]
    await asyncio.gather(*(c[DATABASE].patients.find_one({"_id": "7"}) for c in many))
    after = (await admin.admin.command("serverStatus"))["connections"]["current"]
    print(f"20 idle clients hold {after - before} connections")

    print("\n# 8. Can one transaction use two identities?")
    async with writer.start_session() as session:
        print(await outcome(limited[DATABASE].patients.find_one({}, session=session)))

    print("\n# 9. Fields hidden by role with a view and $$USER_ROLES (MongoDB 7)")
    hide = {"$cond": [{"$in": ["p_billing", "$$USER_ROLES.role"]}, "$card", "$$REMOVE"]}
    pipeline = [{"$set": {"card": hide}}]
    await db.create_collection("patients_view", viewOn="patients", pipeline=pipeline)
    nurse = await user("p_nurse", [("patients_view", ["find"])])
    billing = await user("p_billing", [("patients_view", ["find"])])
    seven = PatientView.find().where(PatientView.id.eq("7"))
    by_card = PatientView.find().where(PatientView.card.eq("c7"))
    for name, client in (("nurse", nurse), ("billing", billing)):
        async with OdeemContext(client[DATABASE]):
            print(name, "reads", (await outcome(seven.one()))[:120])
            print(name, "filters by the hidden field:", (await outcome(by_card.count()))[:60])
            print(name, "reads the collection:", (await outcome(Patient.find().count()))[:60])
    async with OdeemContext(admin[DATABASE]):
        print("write to the view:", (await outcome(PatientView.insert(PatientView(id="v"))))[:120])
        base = Patient.find().where(Patient.id.eq("7"))
        print("by _id: collection", await timed(base.one), "| view", await timed(seven.one))
        ward, ward_view = Patient.ward.eq(3), PatientView.ward.eq(3)
        print("100 documents by index: collection", await timed(
            Patient.find().where(ward).to_list), "| view", await timed(
            PatientView.find().where(ward_view).to_list))  # fmt: skip

    print("\n# 10. Cost inside the process of asking before each operation")
    allowed = frozenset({("patients", "find"), ("patients", "insert")})
    start = time.perf_counter()
    for _ in range(1_000_000):
        ("patients", "find") in allowed  # noqa: B015
    print(f"one set lookup: {(time.perf_counter() - start) * 1000:.0f} ns")

    for client in opened:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
