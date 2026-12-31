# Background tasks

`odeem-tasks` runs work outside the request, such as sending an email, and stores what is pending in your own MongoDB. It is
a separate package, and experimental:

```bash
pip install --pre odeem-tasks
```

Its advantage is that a task is stored in the same transaction as your data. If you do not need that, or have thousands of
small tasks per second, a queue on Redis or RabbitMQ is a better choice.

## Declare and enqueue

A task is data, with a `kind` that is stored. Whoever enqueues it does not need the code that runs it.

```python
import asyncio
from datetime import timedelta

from odeem import Attr, Model, OdeemContext, Ref, default, transaction
from odeem_tasks import Run, Task, TaskRecord, Worker, cancel, retry, task_counts
from pymongo import AsyncMongoClient


class Order(Model, collection="orders"):
    id: Attr[str]
    total: Attr[int]
    receipt: Attr[str | None] = default(None)


class SendReceipt(Task, kind="send_receipt"):
    order: Attr[Ref[Order]]


client = AsyncMongoClient("mongodb://localhost:27017", w="majority")
db = OdeemContext(client["guide"])

# Once, when you deploy.
async with db:
    plan = await TaskRecord.inspect_indexes()
    await db.database[plan.collection].create_indexes(
        [c.declared.to_pymongo() for c in plan.missing if c.declared]
    )

async with db, transaction():
    order = await Order.insert(Order(id="o1", total=20))
    answer = await SendReceipt(order=Ref.to(order)).enqueue()
print(answer.created)  # True
```

If the transaction is aborted, there is no order and no task.

- `enqueue(after=timedelta(hours=1))` or `enqueue(at=date)` delays it.
- `enqueue(key="...")` does not add it while another of the same kind and key has not finished, and returns the identity of
  that one. Its data stays as it was. It needs the index above, and fails without it.
- Do not use a key for "something changed, look again": a change that arrives while the task runs would be missed.
- If the answer is lost, repeat the call with the same `id=`. It works while the task is stored.
- Store references, not files: the data can have up to 1 MB.

```python
async with db:
    first = await SendReceipt(order=Ref(Order, "o2")).enqueue(key="o2", after=timedelta(hours=1))
    again = await SendReceipt(order=Ref(Order, "o2")).enqueue(key="o2")
    print(again.created, again.id == first.id)  # False True
    print(await cancel(first.id))  # True
```

## Run them

A worker is a process of its own. It takes only the kinds it handles:

```python
worker = Worker(db, concurrency=10)


@worker.handles(SendReceipt, attempts=5, timeout=timedelta(minutes=2))
async def send_receipt(task: SendReceipt, run: Run) -> None:
    order = await Order.find().where(Order.id.eq(task.order.id)).one()
    number = f"receipt of {order.total}"  # Here you would send it.
    async with run.finish():
        await Order.update().where(Order.id.eq(order.id)).set(Order.receipt, number).one()
```

In its process, `asyncio.run(worker.run())` runs until `SIGTERM`. In a test, `until_idle=True` ends when there is nothing
left:

```python
await worker.run(until_idle=True)

async with db:
    print((await Order.find().one()).receipt)  # receipt of 20
    print(await TaskRecord.find().count())  # 0
```

- **The client must ask for `w=majority`** and read from the primary, or the worker does not start.
- **A handler can run twice for the same task**, if the process dies before finishing it. What it does outside MongoDB must
  tolerate that: for example, pass `str(run.id)` as the idempotency key of a payment.
- **`run.finish()`** is a transaction that also finishes the task: what you write inside is stored once, with the end of the
  task. Without it, the task finishes when the function returns. It needs a replica set.
- `attempts=1` starts a task at most once. It may not start, if the process dies just after taking it.
- Code that blocks goes in `asyncio.to_thread()`. If it blocks the event loop for a minute, another worker takes the task.
- For something urgent, start a worker that only handles that. There are no priorities.
- To use more CPU, start more processes.

## When something fails

An exception uses up an attempt, and the task is tried again after 10 seconds, then 20, up to an hour. `backoff=` changes
it. Without attempts left, it stays stored:

```python
fragile = Worker(db)


@fragile.handles(SendReceipt, attempts=1)
async def fails(task: SendReceipt, run: Run) -> None:
    raise ConnectionError("smtp.example.com does not answer")


async with db:
    lost = await SendReceipt(order=Ref(Order, "o1")).enqueue()
await fragile.run(until_idle=True)

async with db:
    counts = await task_counts()
    print(counts["send_receipt"].failed)  # 1
    record = await TaskRecord.find().where(TaskRecord.id.eq(lost.id)).one()
    print(record.error)  # ConnectionError
    print(await retry(lost.id))  # True
await worker.run(until_idle=True)
```

- The record and the log only have the class of the error, because the message may contain data. To send it whole to your
  error tracker, pass `on_error=` to the worker: a function that receives the exception and the run.
- `WorkerLost` means that the process died in the last attempt.
- `task_counts()` includes the kinds that no worker handles. Watch `failed`, and an `oldest_due` that falls behind.
- `cancel()` removes a task that has not finished. If it was running, it is stopped, but what it did stays done.

## What is stored

A task that ends well is deleted. `keep=timedelta(days=7)` in `handles()` stores it for that time. A failed one is never
deleted by itself: do it with `TaskRecord.delete()`.

Tasks that are waiting are read with the class you deploy. A new field needs a default value, and an incompatible change is
a new `kind`: keep the handler of the old one until none is left.

## Privileges

Whoever enqueues needs `find`, `insert`, `update` and `listIndexes` on `odeem_tasks`. A worker needs `find`, `update`,
`remove` and `listIndexes`, apart from what its handlers do. Both need `listCollections` on the database, to compare the
indexes.

```python
await client.close()
```
