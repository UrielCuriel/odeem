"""Find, by trying them, the smallest MongoDB privileges that each Odeem operation needs.

Each operation runs as a user whose role has one subset of the actions, from the smallest to the
largest, on one collection. The first ones that work are the answer, not what the manual says.

    ODEEM_AUTH_ADMIN='mongodb://root:root@127.0.0.1:27217/?directConnection=true' \
        uv run python research/authorization/minimal_privileges.py
"""

import asyncio
import os
from collections.abc import Awaitable, Callable
from itertools import combinations
from typing import Any

from odeem import Attr, Contract, Model, OdeemContext, Ref, default, load_refs, transaction
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

DATABASE = "odeem_authz"
ACTIONS = ("find", "insert", "update", "remove", "createCollection", "listIndexes")
WHOLE_DATABASE = ("listCollections",)  # MongoDB ignores this one on a single collection


class Note(Model, collection="notes"):
    id: Attr[str]
    title: Attr[str] = default("")
    views: Attr[int] = default(0)


class New(Model, collection="new_notes"):
    id: Attr[str]


class Title(Contract[Note]):
    title: Attr[str]


async def stored() -> Note:
    # Read by the administrator, so that reading is not part of what is measured.
    async with ADMIN:
        return await Note.find().where(Note.id.eq("a")).one()


async def change_and_save(user: OdeemContext, entity: Note) -> None:
    entity.title = "changed"
    async with user:
        await entity.save()


async def save_stale(user: OdeemContext, entity: Note) -> None:
    """A write that finds nothing: Odeem reads the document to explain why."""
    async with ADMIN:
        await Note.delete().where(Note.id.eq("a")).one()
    entity.title = "changed"
    async with user:
        try:
            await entity.save()
        except PyMongoError:
            raise
        except Exception:  # noqa: BLE001 - NotFoundError is the expected result
            return


async def save_many(user: OdeemContext, entity: Note) -> None:
    entity.title = "changed"
    async with user:
        await Note.save_many([entity])


async def replace(user: OdeemContext, entity: Note) -> None:
    async with user:
        await entity.replace()


async def in_transaction(user: OdeemContext, entity: Note) -> None:
    async with user, transaction():
        await Note.insert(Note(id="t"))


async def stream(user: OdeemContext, entity: Note) -> None:
    async with user, Note.find().stream() as rows:
        async for _ in rows:
            pass


def simple(call: Callable[[], Awaitable[Any]]) -> Callable[[OdeemContext, Note], Awaitable[None]]:
    async def run(user: OdeemContext, entity: Note) -> None:
        async with user:
            await call()

    return run


A = Note.id.eq("a")
OPERATIONS: dict[str, Callable[[OdeemContext, Note], Awaitable[None]]] = {
    "find().to_list()": simple(lambda: Note.find().to_list()),
    "find().select().to_list()": simple(lambda: Note.find().select(Title).to_list()),
    "find().page()": simple(lambda: Note.find().page(5)),
    "find().stream()": stream,
    "find().count()": simple(lambda: Note.find().count()),
    "find().explain()": simple(lambda: Note.find().explain()),
    "load_refs()": simple(lambda: load_refs([Ref(Note, "a")])),
    "inspect_indexes()": simple(Note.inspect_indexes),
    "insert()": simple(lambda: Note.insert(Note(id="z"))),
    "insert_many()": simple(lambda: Note.insert_many([Note(id="y"), Note(id="z")])),
    "insert() in a new collection": simple(lambda: New.insert(New(id="z"))),
    "insert() in a transaction": in_transaction,
    "update().one()": simple(lambda: Note.update().where(A).set(Note.title, "b").one()),
    "update().many()": simple(lambda: Note.update().where(A).set(Note.title, "b").many()),
    "update().one_and_return()": simple(
        lambda: Note.update().where(A).set(Note.title, "b").one_and_return("after")
    ),
    "save()": change_and_save,
    "save() of a deleted document": save_stale,
    "save_many()": save_many,
    "replace()": replace,
    "delete().one()": simple(lambda: Note.delete().where(A).one()),
    "delete().many()": simple(lambda: Note.delete().where(A).many()),
}

admin: AsyncMongoClient[Any] = AsyncMongoClient(os.environ["ODEEM_AUTH_ADMIN"])
ADMIN = OdeemContext(admin[DATABASE])


def as_user(name: str) -> AsyncMongoClient[Any]:
    return AsyncMongoClient(
        os.environ["ODEEM_AUTH_ADMIN"], username=name, password="pw", authSource="admin"
    )


async def reset() -> None:
    await admin[DATABASE]["new_notes"].drop()
    await admin[DATABASE]["notes"].delete_many({})
    await admin[DATABASE]["notes"].insert_one({"_id": "a", "title": "a", "views": 0})


async def main() -> None:
    await admin.drop_database(DATABASE)
    for kind in ("users", "roles"):
        for found in (await admin.admin.command(f"{kind}Info", 1))[kind]:
            name = found.get("user") or found["role"]
            if name.startswith("t_"):
                await admin.admin.command("dropUser" if kind == "users" else "dropRole", name)
    clients: dict[tuple[str, ...], AsyncMongoClient[Any]] = {}
    for size in range(4):
        for actions in combinations(ACTIONS + WHOLE_DATABASE, size):
            name = "t_" + "_".join(actions)
            privileges = [
                {"resource": {"db": DATABASE, "collection": collection}, "actions": granted}
                for collection in ("notes", "new_notes", "")
                if (granted := [a for a in actions if (a in WHOLE_DATABASE) == (not collection)])
            ]
            await admin.admin.command("createRole", name, privileges=privileges, roles=[])
            await admin.admin.command("createUser", name, pwd="pw", roles=[name])
            clients[actions] = as_user(name)
    print("MongoDB", (await admin.server_info())["version"])
    for label, run in OPERATIONS.items():
        minimal: list[tuple[str, ...]] = []
        for actions, client in clients.items():
            if any(set(m) <= set(actions) for m in minimal):
                continue
            await reset()
            entity = await stored()
            try:
                await run(OdeemContext(client[DATABASE]), entity)
            except PyMongoError as error:
                if getattr(error, "code", None) != 13:
                    raise
            else:
                minimal.append(actions)
        print(f"{label:32}", " or ".join("+".join(m) for m in minimal) or "?")
    for client in [*clients.values(), admin]:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
