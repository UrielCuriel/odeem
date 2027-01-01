---
title: Sharing a transaction with PyMongo
description: "Odeem and PyMongo write in the same transaction, whoever started it"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: In Review
tags:
  - transactions
  - pymongo
---

# Sharing a transaction with PyMongo

- For [issue 89](https://github.com/UrielCuriel/odeem/issues/89)
- Not approved yet: there is no code

## Problem

A transaction started by Odeem and one started with PyMongo cannot be combined, and in both directions data is left
behind without an error:

- **PyMongo inside `transaction()`.** What Odeem does not cover goes to PyMongo, and needs the session to take part.
  There is no public way to get it, so that write stays even if the transaction is aborted.
- **Odeem inside a PyMongo transaction.** An application that moves to Odeem one collection at a time needs both in one
  transaction. Today Odeem ignores the open session: PyMongo aborts, and what Odeem wrote stays.

[DESIGN.md](../DESIGN.md), section 11, already promises a way to run PyMongo commands with the session of the context.

## Goals

- One transaction for both, whoever starts it, and only its owner ends it.
- Never write outside a transaction that the code believes is open.
- Entities in memory never claim to be stored when they are not.

**Not goals:** the synchronous API of PyMongo, retrying transactions, and a public encoder of values for raw writes. The
last one is useful also without transactions, so it deserves its own design.

## Proposal

### Odeem starts it

```python
async with db, transaction() as tx:
    await Order.insert(order)
    await db.database["stock"].update_one(filter, change, session=tx.session)
```

`transaction()` gives an object with one property, `session`: the one of PyMongo, as it is. Existing code does not
change.

- It can only be read while the block is open, and from the task that opened it, like any other operation.
- **What is written with PyMongo has none of the guarantees of Odeem**: neither validation, encoding, `UpdatedAt()` nor
  `Revision()`.

### PyMongo starts it

```python
async with client.start_session() as session, await session.start_transaction():
    await legacy_write(session)
    async with db.join(session):
        await Order.insert(order)
```

Inside `join()` everything works as in `transaction()`: each operation uses the session without passing it, only one
task can use it, and another context or transaction cannot be opened inside. When the block ends, it closes its cursors
and **neither commits nor aborts**. An error goes out as it is, and the owner decides.

- A session of another client, or without an open transaction, is an error before sending anything.
- The options of the transaction, such as its write concern, are those of whoever started it.
- Two contexts of the same client can join one after the other. That gives one transaction over two databases.
- On a standalone server MongoDB rejects the first operation, and nothing is written. It becomes
  `UnsupportedTransactionError`, as in `transaction()`.

### If someone ends it in the middle

The session is shared, so other code can commit or abort it while the block is open. PyMongo accepts that, and **the
next operation with that session is written outside any transaction**.

So before each operation in a transaction, Odeem checks `session.in_transaction`, and raises `TransactionError` if it
has ended. The end of a `transaction()` block says the same, instead of the `InvalidOperation` of PyMongo. What PyMongo
writes by itself after that cannot be prevented.

### Entities in memory

When Odeem saves an entity, it remembers what was stored, to send only the changes the next time. In `transaction()` it
forgets that if the transaction does not commit. In `join()` it cannot know: the commit comes later, and PyMongo has no
public way to ask how a transaction ended.

**When a `join()` block ends, the entities go back to what was known before it.** Their values do not change.
Afterwards:

| After the block | The owner aborted | The owner committed |
| --- | --- | --- |
| `save()` of an entity saved inside | Sends the changes, as it should | Sends the same changes again |
| The same with `Revision()` | Sends the changes, as it should | `RevisionConflictError`: read it again |
| `save()` of an entity inserted inside | Error: it was never read | Error: read it again |

The opposite, assuming a commit, loses data: after an abort, `save()` finds nothing to send and returns without an
error. It would also break `session.with_transaction()` of PyMongo, which runs its function again after a transient
error: the second time nothing would be saved.

## Alternatives

- **A parameter `session=` in every operation:** it is what PyMongo does, and forgetting it once is the bug of this
  issue.
- **`transaction(session=...)` instead of `join()`:** the same name would commit in one case and not in the other.
- **A copy of the session that refuses to commit:** PyMongo needs its own class, and the check before each operation is
  enough for Odeem.
- **A method to say that the commit was applied**, so that entities can go on being used without reading them. It can be
  added later without changing anything here. Until someone needs it, it is one more thing to forget.
- **Reading the private state of the PyMongo session** to know how it ended: it can change in any version.

## Evidence

A throwaway prototype, with MongoDB 6.0 and 8.3 and the same result in both:

- The problem as it is today: PyMongo aborts, and the document of Odeem stays.
- With the session, a commit stores both writes and an abort neither, in the two directions and over two databases.
- With the session ended in the middle, the next `insert()` was stored outside the transaction. With the check, it fails
  and stores nothing. That also happens today to whoever takes the session from `odeem.context`.
- The table above for `save()`, and `with_transaction()` with a retry: the second attempt saves the change.
- A session of another client, one without a transaction, and a standalone server: an error, and nothing stored.

**Performance.** The check takes about 0.1 µs for each operation inside a transaction. Outside one it does nothing.

**Not checked:** sharded clusters, a change of primary, and inserting an entity inside `join()` to save it afterwards,
whose row in the table comes from reading the code.

## Consequences

- `transaction()` gives a value, where it gave `None`.
- After a `join()` that was committed, an entity with `Revision()` must be read again before saving it.
- `odeem-tasks` benefits without changes in its queue: `enqueue()` inside `join()` stores the task in the transaction of
  the old code. Its `run.finish()` should give the same object as `transaction()`, in a pull request of its own.

## To decide with the approval

**The entities after a `join()`:** go back to what was known before, or be considered stored. Recommended: go back. The
worst that can happen is reading again, and the other way loses changes without an error.
