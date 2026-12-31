# Writes

```python
from datetime import UTC, datetime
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
    Revision,
    UpdatedAt,
    default,
    omitted,
)
from odeem.errors import ConflictingUpdateError, PartialWriteError, RevisionConflictError


class User(Model, collection="users"):
    id: Attr[Annotated[Id, Generated()]]
    name: Attr[str]
    logins: Attr[int] = default(0)
    password_hash: Attr[Annotated[str, Internal()]]
    revision: Attr[Annotated[int, Revision()]] = default(0)
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


class UserCreate(Contract[User]):
    name: str


class UserPatch(Contract[User]):
    name: str = omitted()


client = AsyncMongoClient("mongodb://localhost:27017")
db = OdeemContext(client["guide"])
```

## Which one to use

| You have | Use |
| --- | --- |
| New data | `User.insert()` |
| Many new documents | `User.insert_many()` |
| A change that does not depend on reading first | `User.update()` |
| An entity you read and modified | `user.save()` |
| Many entities you read and modified | `User.save_many()` |
| A whole document to overwrite | `user.replace()` |

## Insert

From a contract, Odeem fills in the identity, the dates and the revision. Values that the contract does not expose are
passed by name:

```python
async with db:
    ada = await User.insert(UserCreate(name="Ada"), password_hash="<hash>")
    print(ada.name, ada.logins, ada.revision)  # Ada 0 1
```

`User.insert(user)` also takes a complete entity, and stores it as it is.

## Insert many

`insert_many()` sends all the documents together, which is much faster than one `insert()` for each. It takes contracts
or entities, and returns the entities in the same order. Values passed by name go to every document:

```python
async with db:
    team = await User.insert_many(
        [UserCreate(name="Alan"), UserCreate(name="Edsger")], password_hash="<hash>"
    )
    print([user.name for user in team])  # ['Alan', 'Edsger']
```

Every document is validated before anything is sent. MongoDB can still reject some of them, for example because of a
unique index. The others are written, and the error tells which is which by position:

```python
async with db:
    repeated = team[0]
    new = repeated.model_copy(update={"id": Id(), "name": "Barbara"})
    try:
        await User.insert_many([repeated, new])
    except PartialWriteError as error:
        print(sorted(error.failed), type(error.failed[0]).__name__)  # [0] DuplicateKeyError
        print([user.name for user in error.written])  # ['Barbara']
```

- To write all or nothing, call it inside [`transaction()`](context.md).
- If the connection is lost, the driver's error is raised as it is, and part of the documents may be written.
- If those that were written did not reach the write concern you asked for, the error has a `WriteConcernError` as its
  `__cause__`.
- All the entities are in memory at once. Split a very large import into batches of a few thousand.

## Update

An update sends operators and does not read the document first:

```python
this_user = User.update().where(User.id.eq(ada.id))

async with db:
    result = await this_user.set(User.name, "Ada L.").inc(User.logins, 1).one()
    print(result.matched, result.modified)  # 1 1

    # Only the fields that were sent.
    await this_user.apply(UserPatch(name="Ada Lovelace")).one()
```

- `one()` changes at most one document, and `many()` all that match. Both need `where()`.
- `unset(field)` removes the key, which is not the same as setting it to `None`.
- `UpdatedAt()` and `Revision()` fields are updated too.
- Writing inside an embedded model that is not stored does not match, unless the update gives all of its required fields.
  Otherwise half an embedded model would be stored, and the document could not be read.
- To change something inside a list or a dict, or inside an embedded model whose field has a validator, assign the whole
  field. An update that writes inside them is rejected.

An increment is added in MongoDB, so Odeem does not know the result. If it can go past a limit of the field, `inc()` asks
what to do:

```python
class Wallet(Model, collection="wallets"):
    id: Attr[str]
    coins: Attr[Annotated[int, Field(ge=0)]]


async with db:
    await Wallet.insert(Wallet(id="ada", coins=3))
    wallet = Wallet.update().where(Wallet.id.eq("ada"))
    result = await wallet.inc(Wallet.coins, -5, limits="check").one()
    print(result.matched)  # 0
    result = await wallet.inc(Wallet.coins, -2, limits="check").one()
    print(result.matched)  # 1
```

- `limits="check"` leaves out a document where the result would go past the limits, or that does not have the field. The
  check and the write are one atomic step. `matched=0` can also mean that the document does not exist.
- `limits="ignore"` writes it anyway. The document cannot be read until the value is corrected.
- Adding to a field with only `ge=0` needs neither.
- A field with other rules, such as `multiple_of` or a validator, only accepts `limits="ignore"`.
- `inc()` on a document that does not have the field starts from zero, and not from the default of the model.

Two changes to the same field are an error, not a silent choice:

```python
try:
    this_user.set(User.name, "a").set(User.name, "b").compile(now=datetime.now(UTC))
except ConflictingUpdateError as error:
    print(error)  # User: 'name' and 'name' overlap
```

`one_and_return()` finds, changes and returns a document in one atomic command, for example to take a job from a queue.
`sort()` chooses which one when several match, and the result is `None` when none does:

```python
async with db:
    after = await this_user.inc(User.logins, 1).one_and_return("after")
    assert after is not None
    print(after.name, after.logins)  # Ada Lovelace 2
```

## Save

`save()` sends only what changed since the entity was read. It returns `False` if there was nothing to send.

```python
async with db:
    user = await User.find().where(User.id.eq(ada.id)).one()
    user.name = "Grace"
    print(await user.save())  # True
    print(await user.save())  # False
```

Without a revision, two processes that change different fields keep both changes, and the last one wins on the same
field. With a `Revision()` field, an outdated `save()` fails instead:

```python
async with db:
    mine = await User.find().where(User.id.eq(ada.id)).one()
    other = await User.find().where(User.id.eq(ada.id)).one()
    other.logins = 0
    await other.save()

    mine.name = "Hopper"
    try:
        await mine.save()
    except RevisionConflictError:
        print("read it again")  # read it again
```

- A list or a dict is sent whole. An embedded model is sent field by field, unless it is now another variant of a
  union. It is also sent whole if its field has a validator and the model has no `Revision()`, because the validator only
  sees complete values. Then, if two processes change different fields inside it, the last one wins and the other change
  is lost. Add a `Revision()` to get an error instead.
- `save()` only works on an entity that came from MongoDB. To create one, use `insert()`.
- `save()` and `replace()` raise `UnknownFieldsError` rather than erase stored fields that the model does not declare.
  `save()` only knows about those that were there when the entity was read. If another process adds one later inside a
  list or a dict that you change, it is erased, unless that write also raised the `Revision()`. Migrations and the raw
  driver do not raise it.

## Save many

`save_many()` does the same as `save()` on each entity, but sends all the changes together. It returns how many had any:

```python
async with db:
    team = await User.find().where(User.name.in_(["Alan", "Edsger"])).to_list()
    for user in team:
        user.name = user.name.upper()
    print(await User.save_many(team))  # 2
```

It fails like `insert_many()`: every entity is validated first, and `PartialWriteError` tells which ones were not saved.
Each has the error that `save()` would raise, such as `RevisionConflictError`, and keeps its changes as pending.

If the same change applies to every document, `User.update().where(...).many()` is better: it does not need to read them.

Before MongoDB 8, the server cannot tell which updates of a group did not find their document, so Odeem sends them one
by one. The result is the same, without the gain in speed.

## Rules that involve several fields

A partial update cannot check a `@model_validator`, because it does not have the whole document. Odeem rejects the
update, and there are two ways forward:

- `save()`, which validates the whole entity. The model needs a `Revision()` field, so that another write cannot break
  the rule in between.
- `without_model_validators()`, to accept that the rule is not checked in that update.

## Delete

```python
async with db:
    print(await User.delete().where(User.id.eq(ada.id)).one())  # 1
```

It returns how many were deleted. `many()` deletes all that match, and both need `where()`.
