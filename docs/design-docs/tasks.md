---
title: Background tasks
description: "A task queue on MongoDB, in the odeem-tasks package"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: In Review
tags:
  - tasks
  - integrations
---

# Background tasks

- Uriel asked for it (2026-12-31), as an extension outside the core. The design is waiting for approval
- Evidence: throwaway scripts against MongoDB 6.0 and 8.3. They are not the implementation, and nothing of it is written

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
- Let a handler store its result and finish its task in one transaction.
- Typed from end to end, without a plugin, and with a task defined apart from the code that runs it.

**Not goals:** workflows and dependencies between tasks, returning results, a panel, other brokers, and competing in
throughput with Redis or RabbitMQ.

## Proposal

A separate package, `odeem-tasks`, that depends only on `odeem`. The core does not import it or change.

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
- **A worker only takes the kinds it handles.** During a deployment, an old worker leaves the new kinds alone. This also
  replaces named queues and priorities: what is urgent, or slow, gets a worker of its own.
- Each task is stored in the `odeem_tasks` collection inside a `TaskRecord`, a normal model that can be queried even if the
  class of the task is not imported.

### Enqueueing

`enqueue()` writes in the active context, and takes part in the transaction if there is one. It has two options:

- **`at=` or `after=`** delay the task.
- **`key=`** avoids repeating it: while a task with that kind and key is not finished, another is not added, and
  `enqueue()` returns `None` instead of its identity. A running task counts as not finished, so a key must not be used for
  "something changed, look again": the change that arrives during the run would be missed.

Outside a transaction it waits for `majority`, so that a change of primary does not lose a task that was accepted.

### One date says who can take it

A record has a `due` date, and a task can be taken when `due` has passed. There is no other state for what is not finished:

| What happens | `due` |
| --- | --- |
| It is enqueued | Now, or the date asked for |
| A worker takes it | A minute from now, and is renewed while it runs |
| It fails and has attempts left | Later, more each time |
| The worker dies | Nobody renews it, so it passes by itself |
| It finishes, or has no attempts left | None |

A dead worker's task is thus recovered by the same query that takes a new one, without a separate process to look for
them. Taking and renewing use the server's clock, so the clocks of the workers do not matter. The first `due` comes from
the clock of whoever enqueues: if it is ahead, the task waits that much longer.

### Guarantees

- **At least once.** A handler can run twice for the same task: if the process dies after sending the email and before
  finishing, it is sent again. What it does outside MongoDB must tolerate that.
- **One owner.** Each time a task is taken it gets a new token, and finishing, renewing or failing requires it. A worker
  that stalled and lost its task cannot finish it, and its handler is cancelled when it finds out.
- **Exactly once for what is in MongoDB**, if the handler asks for it:

  ```python
  async with run.finish():                         # a transaction that also finishes the task
      await Order.update().where(Order.id.eq(order.id)).set(Order.receipt, receipt).one()
  ```

  If the task now belongs to another worker, the transaction is aborted. If the commit is not confirmed, the task is taken
  again only when it was not applied. As with `transaction()`, a replica set is needed and otherwise it is an error.
- **Order:** the oldest `due` first. It is not strict, because there are several workers and retries.

### Failures

- An exception, or a document that the class cannot read, uses up an attempt and is retried with an increasing wait and a
  random part.
- An attempt counts when the task is taken, so a task that kills the process also runs out of them.
  `attempts=1` therefore means at most once.
- Without attempts left, the record stays with its `failed` date and is never deleted by itself. `retry(id)` puts it back.
- The record keeps the class of the error and not its message, which may contain values. The full error goes to `logging`.
- `timeout=` limits a handler. A handler that blocks the event loop prevents renewing, and would lose its task: blocking
  code goes in `asyncio.to_thread()`.

### Finishing

**A task that ends well is deleted.** The collection stays small, and the result belongs in the application's own models.
`keep=timedelta(days=7)` on a handler keeps its records for that time, with a TTL index. Deleting and keeping cost the
same (1.9 and 2.1 ms).

### The worker

- Each task runs in its own scope of the worker's context. Another database needs another worker.
- `worker.run()` checks that the indexes exist and are built, and otherwise fails naming them. They are declared in
  `TaskRecord`, and created like [any other](indexes.md).
- It asks again as soon as there is room while there are tasks, and every second (`poll=`) when there are none.
- On `SIGTERM` it stops taking tasks and waits for a limited time. What is left is cancelled and put
  back at once. The attempt still counts, so a task with `attempts=1` ends as failed.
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

One run of each case, with the server on the same machine; they give the scale and not a comparison between versions. Taking a
task reads a single document, and as many index keys as kinds, with 50,000 records in the collection.

| | MongoDB 8.3 | MongoDB 6.0 |
| --- | --- | --- |
| Enqueue | 2.0 ms | 2.0 ms |
| Ask when there is nothing | 1.3 ms, 0.56 of them CPU | 1.5 ms, 0.56 of them CPU |
| Take and finish, one at a time | 202 tasks/s | 185 tasks/s |
| The same with 8 at once | 874 tasks/s | 770 tasks/s |
| The same with 100 at once | 729 tasks/s | 516 tasks/s |

- No task was taken twice in any case. With more at once it goes no faster, because they all compete for the oldest one: at
  100, half of the attempts take more than 72 ms.
- So **each process takes tasks one request at a time**, whatever its `concurrency`, and only as many as it has room for.
  Taking 10 per request, a single process reached 1120 per second on MongoDB 8.3, against 379 one by one.
- An idle worker uses about 0.06 % of a CPU.
- Whoever does not install the package pays nothing.

The implementation must repeat these measurements with its own code, and add the cost of Odeem on top of PyMongo.

## Checks for the implementation

These already passed in the scripts, on both versions:

- A task of an open transaction cannot be taken, and does not exist if the transaction is aborted.
- When its time expires another worker takes it, and the first can no longer finish it.
- 100 simultaneous `enqueue()` with the same key store one task. MongoDB rejects some of them with a duplicate key, which
  outside a transaction means that the task exists.
- Inside a transaction, adding a key that already exists does not abort it if it is an upsert. A plain insert does.

And these are to be written: killing a real process in the middle of a handler, an unconfirmed commit, a blocked event loop,
`SIGTERM`, and two workers with different kinds.

## Consequences

- A fifth package to version and publish, `odeem-tasks`.
- The queue shares the load of the application's MongoDB. For thousands of tasks per second another system is needed.
- Changing the fields of a task affects those already waiting, as with any document: a new field needs a default value.
- If two transactions add the same key at once, MongoDB aborts one, and it must be repeated.
- **Periodic tasks are left for a second design.** Meanwhile, an external cron can enqueue with a `key`.
- REFERENCE.md still leaves a queue out of the core. With the implementation, it goes in its list of extensions.

## To decide

1. Is a task that ends well deleted by default? The proposal is yes, with `keep=` for whoever wants a history.
2. Can periodic tasks wait for a second design? The proposal is yes: they need to decide what happens with the runs missed
   while no worker was running.
