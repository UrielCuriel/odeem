---
title: Background tasks
description: "A task queue on MongoDB, in the odeem-tasks package"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: Implemented
tags:
  - tasks
  - integrations
---

# Background tasks

- Uriel asked for it, as an extension outside the core, and approved it (2026-12-31)
- Revised the same day after two reviews in its pull request: ownership, final attempt, durability, keys and limits

## Problem

An application stores an order and must then send an email. Today there are two ways, and both lose something:

- **Doing it after the write**, with `BackgroundTasks` or `asyncio.create_task()`: if the process dies, the email is lost
  and nobody knows.
- **Sending it to a queue in another system**, such as Redis: the order and the message are two writes. If the process
  dies between them there is an order without an email, or an email for an order that was rolled back.

If the queue is in the same MongoDB, the order and its task are stored in one transaction. That is the justification that
[REFERENCE.md](../REFERENCE.md) asks for: it is what a queue gains from being next to the ODM. An application that does
not need it already has good queues.

### What exists

| | Where the queue is | If the worker dies in the middle |
| --- | --- | --- |
| [Beanie 2.4](https://beanie-odm.dev/batteries/queue/), `beanie.queue` | MongoDB | The task stays in `RUNNING`: checked by cancelling a worker and leaving another running for 8 s. No retries are documented |
| [taskiq-mongodb](https://pypi.org/project/taskiq-mongodb/) 0.1.0 | MongoDB | Its documentation says it is delivered again after a timeout of 300 s |
| [arq](https://pypi.org/project/arq/) | Redis | Not checked. It is in maintenance-only mode |
| [Procrastinate](https://procrastinate.readthedocs.io/en/main/howto/production/retry_stalled_jobs.html) | PostgreSQL | The job is recovered by a periodic task that the application adds |

## Goals

- Store a task in the same transaction as the data it is about.
- Never lose a task silently: if a process dies, another one continues; if a task cannot be done, it stays visible.
  This is about delivery: no queue can promise that a handler ends well.
- Let a handler store its result and finish its task in one transaction.
- Typed from end to end, without a plugin, and with a task defined apart from the code that runs it.

**Not goals:** workflows and dependencies between tasks, returning results, a panel, other brokers, and competing in
throughput with Redis or RabbitMQ.

## Proposal

A separate package, `odeem-tasks`, that depends only on `odeem`. The core does not import it or change. Like
`odeem-migrations`, it uses modules of `odeem` that are not public API (`context`, `codec`), with a narrow version range. Every
command goes through the same `operation()` as the core, so the rules of scopes and transactions apply to it.

```python
class SendReceipt(Task, kind="send_receipt"):      # shared by whoever enqueues and whoever runs
    order: Attr[Ref[Order]]

async with db, transaction():
    order = await Order.insert(data)
    await SendReceipt(order=Ref.to(order)).enqueue()
```

```python
worker = Worker(db, concurrency=10)                # only in the process that runs tasks

@worker.handles(SendReceipt, attempts=5)
async def send_receipt(task: SendReceipt, run: Run) -> None:
    ...

asyncio.run(worker.run())
```

### A task is data

- `Task` is an embedded model, so it has the types, validation and BSON encoding of Odeem. Its constructor asks for exactly
  its own fields.
- `kind` is written by hand and stored, so renaming the class does not affect what is waiting. Two classes with the same
  kind are an error in the worker.
- The handler is registered in the worker and not in the class. A web process can enqueue without importing what sends the
  email.
- **A worker only takes the kinds it handles**, from its own list: a stored name never imports or runs anything. During a
  deployment, an old worker leaves the new kinds alone.
- There are no named queues or priorities. Inside a worker all kinds share one order, so what is urgent, or slow, needs
  a worker of its own.
- Each task is stored in the `odeem_tasks` collection inside a `TaskRecord`, a normal model that can be queried even if the
  class of the task is not imported.

### Enqueueing

`enqueue()` writes in the active context, and takes part in the transaction if there is one. It returns the identity of
the task and whether this call created it.

- **`at=` or `after=`** delay the task.
- **`key=`** avoids repeating it: while a task with that kind and key is not finished, another is not added, and the
  identity returned is that of the existing one. The first data wins, even if the new one is different.
  - A running task counts as not finished, so a key must not be used for "something changed, look again": the change that
    arrives during the run would be missed.
  - It is not a memory of what was done. Once the task finishes or fails, the key is free again.
  - The index is unique over kind and key, and covers only the records whose key is a text and whose `due` is a date. One
    without a key, failed or finished is outside, whether the field is missing or null.
  - **Without that index a key guarantees nothing**, and a task may be enqueued before any worker starts. So the first
    `enqueue()` with a key in each process and database checks the index and fails if it is missing or different. It does not
    create it, and does not notice if someone deletes it later. The check is a separate read, also inside a transaction.
- **`id=`** is for whoever must repeat a call whose answer was lost. If the record exists with the same kind, key and data,
  its identity is returned; if any of them differs, it is an error. It holds while the record exists: until it finishes,
  or for the time of `keep=` after that. Later, the task would be added again.

If two calls clash, `enqueue()` repeats the same write instead of looking for the other task, which could have finished in
between. The identity it returns is that of a record that was there when MongoDB answered. Inside a transaction it cannot
be repeated, and the error comes out.

Outside a transaction it waits for `majority`, so that a change of primary does not lose a task that was accepted. Inside
one, the task is as durable as the data next to it: both stay or both are lost.

### One date says who can take it

A record has a `due` date, and a task can be taken when `due` has passed:

| State | `due` | Token | Other |
| --- | --- | --- | --- |
| Waiting, new or to be retried | When it can start | None | `attempt` tells them apart |
| Running | A minute from when it was taken or renewed | That of its worker | |
| Abandoned | Passed | That of the dead worker | |
| Failed | None | None | `failed` date |
| Finished | None | None | Deleted, or `expires` date |

A dead worker's task is recovered by the same query that takes a new one, without a separate process to look for them.
Taking and renewing use the server's clock, so the clocks of the workers do not matter. The first `due` comes from the
clock of whoever enqueues: if it is ahead, the task waits that much longer.

**Taking a task** is one conditional write that sets a new token, counts the attempt and moves `due`. If the attempts were
already used up, the same write marks the task as failed instead. So a task whose last worker died does not stay forever,
nor run once too often.

**Taking several** needs three steps, because MongoDB does not say which documents an update changed: read candidates,
update those that can still be taken with a token of this request, and read back those that have that token. Only these are
run. If an answer is lost, what was taken and not read back expires like that of a dead worker, with one attempt less.

**The token is the ownership.** Renewing, failing and finishing require it. When the time passes the owner does not lose
the task yet: it loses it when another one takes it, or when it is marked as failed. Until then a late renewal is valid,
and afterwards it finds nothing. None of this proves that the old process has stopped.

### Guarantees

- **Delivered at least once, up to its attempts.** A handler can run twice for the same task: if the process dies after
  sending the email and before finishing, it is sent again. What it does outside MongoDB must tolerate that.
- **`attempts=1` starts at most once.** It may not start: the attempt is spent when the task is taken, and the process can
  die before calling the handler.
- **One owner.** A worker that lost its task cannot finish it, and its handler is cancelled when it finds out.
- **Order:** the oldest `due` first. It is not strict, because there are several workers and retries.
- **One set of writes to MongoDB is applied once**, if the handler asks for it:

  ```python
  async with run.finish():                         # a transaction that also finishes the task
      await Order.update().where(Order.id.eq(order.id)).set(Order.receipt, receipt).one()
  ```

It covers what is written inside that block and nothing else: not what the handler wrote before it, nor other systems.

- The block **starts by finishing the task**. If it now belongs to another worker, it fails before running the body. From
  there on nobody else can take it: whoever tries waits for the transaction. Finishing at the end is worse, because a
  renewal in between makes MongoDB abort the transaction.
- Renewals stop just before the block, after a last one, and never use its session. They do
  not come back: after the block, either the task is finished or the attempt has failed.
- It is used once, and not inside another transaction. An error inside it aborts it and counts as a failed attempt. An
  error after it is only logged: the task is already finished.
- If the commit is not confirmed (`UnknownCommitResultError`), the worker does not guess, nor run the handler or renew
  again. Once the transaction has been left, it marks the attempt as failed with its token. If that finds the record, the
  commit was not applied and the task is retried. If it finds nothing, or gets no answer, the outcome is logged as unknown
  and not as success: the commit may have been applied, or another worker may have the task.
- A rival that waits for the block may get a conflict or run out of time. For its worker that is the same as MongoDB not
  answering: it waits and goes on.
- As with `transaction()`, a replica set is needed and otherwise it is an error.

**Durability.** Every write of the queue outside a transaction waits for `majority`, and every read that decides something
goes to the primary, whatever the client has configured.

A commit uses the configuration of the client, because `transaction()` does not set it. So **the client of a worker must
ask for `w=majority` explicitly**, and read from the primary; otherwise the worker does not start and says what is missing.
Not saying anything is not enough, because
[the default of the server can be `w: 1`](https://www.mongodb.com/docs/manual/reference/mongodb-defaults/). Whoever only enqueues
is not forced: in a transaction, the task is as durable as the data of the application.

### Failures

- An exception, or a document that the class cannot read, uses up an attempt and is retried with an increasing wait and a
  random part.
- Without attempts left, the record stays with its `failed` date and is never deleted by itself. `retry(id)` puts it back
  with its attempts at zero, only if it is failed. If its key is in use by a newer task, it is an error and nothing changes.
- **The attempts are those of the worker that takes the task**, like `timeout=` and `keep=`; the record only counts them. If
  two versions of the application have different limits, the lower one can end a task that the other would retry. It stays
  as failed, and `retry()` recovers it. `attempts=1` is only a guarantee when every worker says so.
- The record and the log have the class of the error, the kind and the identity, but neither the message nor the data, which
  may contain values. Whoever wants the full error receives it in `on_error=`. It is called once the attempt is
  recorded and for a limited time; if it fails or takes longer, that is logged and the worker goes on.
- `timeout=` limits a handler. A handler that blocks the event loop prevents renewing, and would lose its task: blocking
  code goes in `asyncio.to_thread()`. A thread cannot be cancelled, and may go on after its task is lost.

### Seeing what is there

- `task_counts()` gives, per kind, how many are waiting, running, abandoned and failed, and the oldest `due`. It includes
  the kinds that no worker handles, which would otherwise wait forever unnoticed.
- `cancel(id)` removes a task that has not finished, and says whether it did. It stops later deliveries and undoes nothing:
  a handler that was running finds out when it renews, and may have done part of its work. Between cancelling and
  finishing, the first one wins.
- Failed tasks are cleaned with a normal `TaskRecord.delete()`.

### Limits

Data over 1 MB and keys over 512 bytes are rejected when enqueueing: a task should have references and not files.
`attempts`, `concurrency` and `poll` have a maximum. If MongoDB does not answer, the worker waits longer each time.

### Finishing

**A task that ends well is deleted.** The collection stays small, and the result belongs in the application's own models.
`keep=timedelta(days=7)` on a handler keeps its records for that time, with a TTL index on
a date that only they have: a failed or waiting task is never deleted by it. MongoDB deletes them some time after that date.
Deleting and keeping cost the
same (1.9 and 2.1 ms).

### The worker

- Each task runs in its own scope of the worker's context. Another database needs another worker.
- `worker.run()` checks that the indexes exist, are built and have nothing unverified, and otherwise fails naming them. They
  are declared in `TaskRecord`, and created like [any other](indexes.md): a worker never creates them.
- It only takes as many tasks as it can start at once.
- It asks again as soon as there is room while there are tasks, and every second (`poll=`) when there are none.
- On `SIGTERM` it stops taking tasks, and keeps renewing while it waits for a limited time. Then it cancels what is left. A
  handler that stopped gives its task back at once; one that did not keeps it until its time passes. The attempt counts, so
  a task with `attempts=1` ends as failed.
- Whoever enqueues needs to find, insert and update in `odeem_tasks`, and a worker to find, update and remove. Both need to
  list its indexes and the collections of the database. A worker without permission to take tasks ends with the error
  instead of waiting.
- `run(until_idle=True)` ends when nothing can be taken, for tests.
- It is one process. To use more CPU, start more.

## Alternatives

- **Using only what exists:** Redis or RabbitMQ with taskiq is the better choice for many small tasks, and the guide will
  say so. They cannot store the task in the application's transaction.
- **A taskiq broker on Odeem:** it brings the worker already made. But acknowledging a message is separate from what the
  handler writes, so there would be no `run.finish()`, and the message is opaque to the metadata. There is already one for
  MongoDB.
- **Each task as a model of one collection, with [`Kind()`](inheritance.md):** it was the first idea. The base model fails
  with kinds that are not imported, so the queue could not be inspected from every process, and Pyright asks for `id` and
  `kind` in each constructor.
- **A `state` field and a process that recovers what was abandoned:** two sources for the same fact, and something else
  that can stop.
- **Change streams instead of asking every second:** they remove the wait but need a replica set and a permanent cursor,
  and asking is still needed for delayed tasks and for those of a dead worker. It can be added later without changing the
  API.
- **Functions with a decorator, as in Celery:** less code, but whoever enqueues must import the function, and its arguments
  have no metadata.

## Performance

`benchmarks/tasks.py`: median of 5 rounds of 400 tasks, with MongoDB 8.3 on the same machine.

| Per task | Total | CPU |
| --- | --- | --- |
| `insert_one` with PyMongo | 1.78 ms | 0.54 ms |
| `enqueue()` | 1.93 ms | 0.63 ms |
| `enqueue(key=)` | 2.19 ms | 0.64 ms |
| 10 loops with PyMongo, taking and deleting | 1.21 ms | 0.68 ms |
| `Worker` with `concurrency=10`, and a handler that does nothing | 1.24 ms | 0.75 ms |
| The same with `run.finish()` | 1.88 ms | 1.58 ms |

- The loops with PyMongo do not renew, retry or check who owns the task. The worker adds about 10 % of CPU to them, and
  reaches about 800 tasks per second.
- `run.finish()` is a transaction for each task, preceded by a renewal.
- An idle worker uses 0.25 % of a CPU.
- Each process takes tasks one request at a time, and only as many as it has room for. In the first scripts, with 100
  requests at once competing for the oldest task, half of them took more than 72 ms.
- Whoever does not install the package pays nothing.

## Evidence

`packages/odeem-tasks/tests/`, against MongoDB 6, 7 and 8:

- Processes killed with `SIGKILL` before the handler, during it, and after its effect, with one and two attempts.
- Lost answers when enqueueing, taking, renewing, finishing, putting back and failing, and lost commits. A proxy lets the
  server do each one and closes the connection.
- A blocked event loop, a handler that ignores cancellation, an `on_error=` that fails or hangs, `SIGTERM`, and stopping
  without a database.
- Simultaneous keys, also while they are released, and `cancel()` against finishing.

Two scripts need another kind of server, so they are not in the tests:

- `research/tasks/failover.py`: 600 tasks on a replica set of three, with a change of primary and another one stopped. Seven
  runs were interrupted and repeated, and there were exactly 600 effects.
- `research/tasks/privileges.py`: the privileges in the guide, one by one, on a server with access control.

**Not checked:** sharded clusters, a secondary that lags behind (nothing is read from one), and a thread that goes on after
its task is lost. The package is experimental until it has been used in a real application.

## Consequences

- A fifth package to version and publish, `odeem-tasks`.
- The queue shares the load of the application's MongoDB. For thousands of tasks per second another system is needed.
- Changing the fields of a task affects those already waiting, as with any document: a new field needs a default value. An
  incompatible change is a new `kind`, or a [migration](migrations.md).
- If two transactions add the same key at once, MongoDB aborts one, and it must be repeated.
- **Periodic tasks are left for [a second design](periodic-tasks.md).** Meanwhile, an external cron can enqueue with a `key`.

## Decided with the approval

1. A task that ends well is deleted by default, with `keep=` for whoever wants a history or needs to repeat a lost
   `enqueue()` safely.
2. Periodic tasks wait for a second design: they need to decide what happens with the runs missed while no worker was
   running.
