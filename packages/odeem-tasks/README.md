# odeem-tasks

Background tasks on MongoDB, on top of [Odeem](https://github.com/UrielCuriel/odeem/tree/main/packages/odeem). A task is stored in the same
transaction as the data it is about, so there is never one without the other. It is experimental.

```bash
pip install --pre odeem-tasks
```

```python
class SendReceipt(Task, kind="send_receipt"):
    order: Attr[Ref[Order]]


async with db, transaction():
    order = await Order.insert(OrderCreate(total=20))
    await SendReceipt(order=Ref.to(order)).enqueue()
```

```python
worker = Worker(db, concurrency=10)


@worker.handles(SendReceipt, attempts=5)
async def send_receipt(task: SendReceipt, run: Run) -> None: ...


asyncio.run(worker.run())
```

- If the process dies, another worker takes the task. If it cannot be done, it stays stored as failed.
- A task can run more than once, so what it does outside MongoDB must tolerate it. What it writes in `run.finish()` is
  stored exactly once, together with the end of the task.
- The client of a worker must ask for `w=majority`, and `run.finish()` needs a replica set.
- Its indexes are declared in `TaskRecord` and are not created by themselves.
- `worker.schedule()` enqueues a task every night, every 15 minutes or with a calendar of your own, once among all the
  workers and without another process.
- For thousands of small tasks per second, use a queue on Redis or RabbitMQ instead.

The [guide](https://github.com/UrielCuriel/odeem/blob/main/docs/guide/tasks.md) explains the rest.
