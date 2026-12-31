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
- Odeem never writes outside the transaction of its block, as long as the owner of a joined session keeps it open.
- Entities in memory never claim to know what is stored when they do not.

**Not goals:** the synchronous API of PyMongo, retrying transactions, and a public encoder of values for raw writes. The
last one is useful also without transactions, so it deserves its own design.

**Not a security boundary either.** Whoever has the session can keep it, and use it from other tasks and on every
database of its client. PyMongo only rejects it in another client.

## Proposal

### Odeem starts it

```python
async with db, transaction() as tx:
    await Order.insert(order)
    await db.database["stock"].update_one(filter, change, session=tx.session)
```

`transaction()` gives an object with one property, `session`: the one of PyMongo. Existing code does not change.

- It can only be read while the block is open, and from the task that opened it, like any other operation.
- **It cannot end the transaction.** Inside the block, `start_transaction()`, `commit_transaction()`,
  `abort_transaction()` and `with_transaction()` of that session raise `TransactionError`. So the block never commits a
  transaction other than its own. Odeem created the session, and replaces those public methods in that object alone.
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

### If the owner of a joined session ends it in the middle

The session belongs to the caller, so Odeem does not change it. If the caller commits or aborts it while the block is
open, PyMongo accepts that, and **the next operation with that session is written outside any transaction**.

So before each operation, and each step of a cursor, Odeem checks `session.in_transaction` and raises `TransactionError`
if it has ended.

**What the caller must respect:** not to end the transaction and start another one in the same session while the block
is open. Odeem would write in the new one, and cannot notice: PyMongo has no public way to tell two transactions of a
session apart.

### Entities in memory

When Odeem reads or saves an entity, it remembers what was stored, to send only the changes the next time. What it
learns inside a transaction is true only if the transaction commits. There are three outcomes:

| Outcome | When | What the entity knows afterwards |
| --- | --- | --- |
| Committed | `transaction()` got the confirmation | What it learned inside |
| Aborted | `transaction()` failed before sending the commit, or MongoDB rejected it | What it knew before the block |
| Unknown | The confirmation was lost, or the task was cancelled while committing. **`join()`, always** | Nothing |

An entity that was read inside, or returned by an update or an upsert, knew nothing before. So an abort also leaves it
with nothing.

**With nothing known, `save()`, `save_many()` and `replace()` raise `NotLoadedError` and send nothing**, even if there
seems to be nothing to save. The message says to read it again. The values in memory do not change. This covers every
entity read or written inside, also the ones loaded before, and their copies. The others are not affected, and neither
are the updates and deletes that go by a filter.

An entity created by hand and never loaded can still be used with `insert()` or `replace()` after an abort, as today.

With `join()`, this means:

- **`session.with_transaction()` must read its entities inside the function**, because PyMongo may run it again. With an
  entity from outside, the second attempt fails with the error above, and nothing is stored.
- An entity saved in one `join()` must be read again to save it in the next one, also in the same transaction. One block
  around both avoids it.

This also corrects three failures of `transaction()` today, with only Odeem in the code:

- An entity read inside keeps values that were aborted. Then `save()` finds nothing to send, returns `False` and the
  change is lost.
- If the confirmation of the commit is lost, the entity goes back as if it had been aborted.
- A copy made inside does not go back when the transaction is aborted.

**How:** what is learned inside points to one small object of the transaction with its outcome, instead of a list of
entities to undo. Nothing keeps the entities of a long `stream()` in memory, and copies share the outcome.

### Leaving the block

- Odeem closes its cursors in both cases. In `transaction()` it also ends the session; in `join()` the caller does.
- If the block failed, its error goes out as it is, with the labels that PyMongo needs to try again. A cursor that fails
  to close is added as a note. Today it hides the first error.
- If the block did not fail and a cursor fails to close, that is the error: `transaction()` aborts, and in `join()` the
  owner decides.
- The outcome is set before anything that can be cancelled.

## Alternatives

- **A parameter `session=` in every operation:** it is what PyMongo does, and forgetting it once is the bug of this
  issue.
- **`transaction(session=...)` instead of `join()`:** the same name would commit in one case and not in the other.
- **After a `join()`, going back to what was known before it**, which the first version of this document recommended. If
  the owner committed, `save()` sends the same changes again, and overwrites what another process wrote in between.
- **After a `join()`, assuming a commit:** after an abort, `save()` finds nothing to send, and the change is lost.
- **Refusing to end a joined session**, as in `transaction()`: it would change an object that is not of Odeem.
- **A method to say that the commit was applied**, so that entities can go on being used without reading them. It can be
  added later without changing anything here, because the outcome is one object.
- **Only a warning in the guide about entities read inside:** the change would still be lost without an error.
- **Reading the private state of the PyMongo session** to know how it ended: it can change in any version.

## Evidence

Throwaway prototypes. The first ran with MongoDB 6.0 and 8.3, and on a sharded cluster with one shard:

- The problem as it is today: PyMongo aborts, and the document of Odeem stays.
- With the session, a commit stores both writes and an abort neither, in the two directions and over two databases.
- With the session ended in the middle, the next `insert()` was stored outside the transaction. With the check, it fails
  and stores nothing.
- A session of another client, one without a transaction, and a standalone server: an error, and nothing stored.

The second ran with MongoDB 8.3 on a replica set, also with failures injected in the commit:

- The outcomes, for an entity inserted, read, returned by an update, saved, saved with `save_many()`, replaced and
  copied. Each with a commit, an abort, a commit applied whose confirmation is lost, one that did not arrive, and
  `join()` with both ends. Another process wrote before the next `save()`: with an unknown outcome, that write stayed.
- A task cancelled while committing: the change was stored, and `save()` asks to read again.
- `with_transaction()` tried again: it stores the change if the function reads, and raises the error if not.
- Ending the transaction from `tx.session`: an error, and nothing stored.
- A write conflict in `save()`, `save_many()` and `insert_many()` keeps its label, and the second attempt is stored.

**Performance.** The check takes about 0.1 µs for each operation inside a transaction. Reading 1,000 small documents
inside one went from 2.8 to 3.8 ms, about 1 µs for each, because the prototype looks for the transaction once per
document. The code must look for it once per read. Outside a transaction, a read must pay only one comparison: the
prototype, which also looks once per document there, took 2.95 ms instead of 2.8.

**Not checked:** a transaction over several shards, a real change of primary, and an upsert, whose behavior comes from
reading the code.

## Tests

Against a real replica set, unless it says otherwise. Each one looks at what is stored and at what the entity knows:

- Commit and abort in both directions, reading the result with PyMongo, and over two databases with two `join()`.
- Every outcome, for each way to read or write an entity, a copy and an entity that was not touched, followed by
  `save()`, `save()` with nothing to send, `save_many()` and `replace()`, with and without `Revision()`. Another process
  writes in between.
- Unknown outcomes: the confirmation lost with the commit applied and not applied, a change of primary, and a task
  cancelled while committing and while closing cursors.
- Several `join()` in one transaction, and two transactions one after the other in the same session.
- `with_transaction()` with a write conflict on the first attempt, reading inside and with an entity from outside.
- A joined session ended in the middle by a commit and by an abort: the next read, write and cursor step fail, and
  nothing is stored outside. `tx.session` cannot be ended.
- A cursor that fails to close, when the block fails and when it does not.
- Errors before sending anything: another client, no open transaction, `join()` inside `transaction()` or another
  `join()`, another context inside, and `tx.session` after the block or from another task.
- Standalone server: `UnsupportedTransactionError`, and nothing stored.
- Cost of each operation and of a list read, inside and outside a transaction, before and after, and the memory of a
  long `stream()` inside one.

## Consequences

- `transaction()` gives a value, where it gave `None`.
- After a `join()`, the entities read or written inside must be read again before saving them.
- After a `transaction()` that did not commit, or whose outcome is unknown, `save()` may raise an error where it could
  lose a change or repeat it.
- It covers what [issue 44](https://github.com/UrielCuriel/odeem/issues/44) asks about the entities after an unknown
  commit. The rest of that issue stays open.
- `odeem-tasks` benefits without changes in its queue: `enqueue()` inside `join()` stores the task in the transaction of
  the old code. Its `run.finish()` should give the same object as `transaction()`, in a pull request of its own.

## To decide with the approval

**The entities after a `join()`:** they must be read again before saving them. The cost is one more read when the owner
committed. The two alternatives avoid it, but one loses changes and the other overwrites those of others, both without
an error.
