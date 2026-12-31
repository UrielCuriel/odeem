# Odeem

> One model. Many forms.

The metadata-first MongoDB ODM for modern Python. Declare an entity once with Pydantic, and reuse its types,
constraints and names in queries, updates and API contracts.

**This is an alpha.** The API can change in any release, and it is not ready for production.

- **Typed fields.** `Note.title.eq(5)` and a field from another model are errors in Pyright, mypy and ty, with
  no plugin and no generated code.
- **Contracts.** Input, patch and output models that inherit constraints from the entity and never expose an
  internal field by accident.
- **Explicit context.** Models are never bound to a database. The target is resolved when an operation runs,
  and running without one is an error.
- **Inspectable.** Metadata and commands can be read and tested without a connection.

## Install

Odeem needs Python 3.14 or later. It is tested with MongoDB 6, 7 and 8; transactions need a replica set.

```bash
pip install --pre odeem
```

## Example

```python
import asyncio
from datetime import datetime
from typing import Annotated

from pydantic import Field
from pymongo import AsyncMongoClient

from odeem import (
    Attr,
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


class User(Model, collection="users"):
    id: Attr[Annotated[Id, Generated()]]
    name: Attr[Annotated[str, Field(max_length=60)]]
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


# Built and inspected without a connection.
by_name = User.find().where(User.name.eq("Ada"))
print(by_name.compile().filter)  # {'name': {'$eq': 'Ada'}}


async def main(uri: str) -> None:
    client = AsyncMongoClient(uri)
    db = OdeemContext(client["example"])

    async with db:
        user = await User.insert(UserCreate(name="Ada"), password_hash="<hash>")

        # MongoDB only sends the fields of the contract.
        public = await User.find().where(User.id.eq(user.id)).select(UserPublic).one()
        print(public.model_dump_json())

        this_user = User.update().where(User.id.eq(user.id))
        async with transaction():
            await this_user.apply(UserPatch(name="Ada L.")).one()

        # A single atomic command.
        updated = await this_user.inc(User.logins, 1).one_and_return("after")
        print(updated)

        # Only sends the name: the login counted above is not overwritten.
        user.name = "Grace"
        await user.save()

    await client.close()


if __name__ == "__main__":
    asyncio.run(main("mongodb://localhost:27017/?replicaSet=rs0"))
```

Contracts are Pydantic models, so FastAPI accepts them as request bodies and as `response_model`.
[odeem-adapters](https://github.com/UrielCuriel/odeem/tree/main/packages/odeem-adapters), a separate package, activates
the context of each request.

## Saving an instance

`save()` sends only the fields that changed since the entity was read, as at the end of the example.

Two processes that change different fields do not overwrite each other. To also detect that the document changed
since you read it, declare `revision: Attr[Annotated[int, Revision()]] = default(0)`: an outdated `save()` raises
`RevisionConflictError`. `await user.replace()` overwrites the whole document.

## Good to know

- Inside async generators, including FastAPI dependencies with `yield`, activate the context with
  `async with db.scope():`.
- Declaring an index, with `UniqueIndex()` or by overriding `Model.indexes()`, does not create it.
  `await User.inspect_indexes()` reports what is missing or different, and changes nothing.
- A model with a `@model_validator` rejects partial updates unless you call `without_model_validators()`,
  because the rule cannot be checked without the whole document.
- `save()` writes a list or a dict as a unit, and embedded models field by field. On a model with a
  `@model_validator` it needs a `Revision()` field, because a concurrent write could break the rule.
- Unknown keys in stored documents are ignored when reading and kept when updating. `save()` and `replace()`
  raise an error rather than erase them.
- `Attr[Ref[User]]` stores only the identity of a user. Reading it never runs another query: load the entities with
  `await load_refs(m.user for m in members)`. There are no foreign keys or cascades.
- `Order.find().group(Sales)` counts, adds and averages inside MongoDB. `Sales` is a `Group[Order]` that declares each
  field of the result.
- `page = await query.page(20, after)` returns `page.items` and `page.next`, the cursor for the following page. Ties
  are broken by identity, so nothing is repeated or skipped. The cursor contains the values of the sort fields.
- What an external client may filter and sort by is declared with a separate package,
  [odeem-filters](https://github.com/UrielCuriel/odeem/tree/main/packages/odeem-filters).
- Creating indexes and migrations are not implemented.

## Links

[Guide](https://github.com/UrielCuriel/odeem/tree/main/docs/guide) ·
[Changelog](https://github.com/UrielCuriel/odeem/blob/main/packages/odeem/CHANGELOG.md) ·
[Design documents](https://github.com/UrielCuriel/odeem/tree/main/docs) ·
[Apache-2.0](https://github.com/UrielCuriel/odeem/blob/main/LICENSE)
