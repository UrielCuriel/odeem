# Context and transactions

Models and queries never hold a database. The database is resolved when an operation runs, from the context that is
active at that moment.

```python
from pymongo import AsyncMongoClient

from odeem import Attr, Model, OdeemContext, default, transaction
from odeem.errors import NoActiveContextError


class Account(Model, collection="accounts"):
    id: Attr[str]
    balance: Attr[int] = default(0)


client = AsyncMongoClient("mongodb://localhost:27017/?replicaSet=rs0")
db = OdeemContext(client["guide"])

async with db:
    await Account.insert(Account(id="ada", balance=10))
    print(await Account.find().count())  # 1
```

Creating an `OdeemContext` does not connect, create indexes or register models. The client is yours: create it once, and
close it when the program ends.

Without an active context, the operation fails before it reaches MongoDB. There is no default database:

```python
try:
    await Account.find().count()
except NoActiveContextError:
    print("no context")  # no context
```

For a single operation, `using=` does the same as a block:

```python
print(await Account.find().count(using=db))  # 1
```

## Several databases

Contexts can be nested, and the outer one comes back when the inner block ends. Each task has its own active context,
so one request does not affect another.

```python
archive = OdeemContext(client["guide_archive"])

async with db:
    async with archive:
        print(await Account.find().count())  # 0
    print(await Account.find().count())  # 1
```

A task started inside the block inherits its context, and must finish before the block ends. After that, its operations
raise `ExpiredContextError`.

## Async generators

Inside an async generator, activate the context with `db.scope()`. Python may close the generator from another task, and
`async with db:` cannot handle that.

```python
async def names():
    async with db.scope():
        for account in await Account.find().to_list():
            yield account.id


print([name async for name in names()])  # ['ada']
```

## Transactions

```python
async with db:
    await Account.insert(Account(id="bob"))
    try:
        async with transaction():
            await Account.update().where(Account.id.eq("ada")).inc(Account.balance, -5).one()
            await Account.update().where(Account.id.eq("bob")).inc(Account.balance, 5).one()
            raise RuntimeError("something failed")
    except RuntimeError:
        pass
    print([a.balance for a in await Account.find().sort(Account.id.asc()).to_list()])  # [10, 0]
```

The transaction is committed when the block ends, and aborted if it raises. Every operation inside it takes part, with
no session to pass around.

- It needs a replica set or a sharded cluster. On a standalone server it raises `UnsupportedTransactionError` before
  writing anything.
- Only the task that opened it can use it, so do not use `asyncio.gather()` inside.
- Transactions cannot be nested, and Odeem does not retry them.
- `UnknownCommitResultError` means that MongoDB did not confirm the commit. It may have been applied.
