"""Walkthrough of Odeem from start to finish.

ODEEM_MONGO_RS='mongodb://127.0.0.1:27117/?directConnection=true' \
    uv run python research/p0/demo.py
"""

import asyncio
import os
from datetime import datetime
from typing import Annotated

from odeem import (
    Attr,
    BsonName,
    Contract,
    CreatedAt,
    Generated,
    Id,
    Internal,
    Model,
    OdeemContext,
    UpdatedAt,
    default,
    omitted,
    transaction,
)
from odeem.errors import NoActiveContextError
from pydantic import Field
from pymongo import AsyncMongoClient


class User(Model, collection="users"):
    id: Attr[Annotated[Id, Generated()]]
    name: Attr[Annotated[str, Field(max_length=60), BsonName("n")]]
    logins: Attr[int] = default(0)
    password_hash: Attr[Annotated[str, Internal()]]
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


class UserCreate(Contract[User]):
    name: str


class UserPatch(Contract[User]):
    name: str = omitted()


class UserPublic(Contract[User]):
    id: Id
    name: str


async def main() -> None:
    query = User.find().where(User.name.eq("Ada")).select(UserPublic)
    print("Without a connection:", query.compile())
    try:
        await query.to_list()
    except NoActiveContextError as error:
        print("Without a context:", error)

    client: AsyncMongoClient = AsyncMongoClient(os.environ["ODEEM_MONGO_RS"])
    left, right = OdeemContext(client["odeem_demo_a"]), OdeemContext(client["odeem_demo_b"])
    try:
        async with left:
            user = await User.insert(UserCreate(name="Ada"), password_hash="<hash>")
            print("Inserted:", user)
            print("Public:", (await query.one()).model_dump_json())
            async with right:
                print("In the other database:", await query.to_list())
            async with transaction():
                await User.update().where(User.id.eq(user.id)).apply(UserPatch(name="Ada L.")).one()
            bump = User.update().where(User.id.eq(user.id)).inc(User.logins, 1)
            print("Atomic:", await bump.one_and_return("after"))
    finally:
        await client.drop_database("odeem_demo_a")
        await client.drop_database("odeem_demo_b")
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
