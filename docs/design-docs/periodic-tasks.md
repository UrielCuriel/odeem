---
title: Periodic tasks
description: "Schedules that enqueue tasks, in the odeem-tasks package"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: In Review
tags:
  - tasks
---

# Periodic tasks

- The second design that [Background tasks](tasks.md) left pending when it was approved (2026-12-31)
- Not approved yet: there is no code

## Problem

An application must clean up every night or send a summary on Mondays. With `odeem-tasks` alone it needs an external
cron that enqueues, which is one more thing to deploy and watch. Putting a timer in each worker is not enough: with three workers the
summary is sent three times, and if none is running at that moment it is never sent.

### What exists

| | Who decides that it is time | Runs missed while nothing was running |
| --- | --- | --- |
| [Celery beat](https://docs.celeryq.dev/en/main/userguide/periodic-tasks.html) | One separate process. With two, tasks are duplicated | Its guide does not say |
| [Procrastinate](https://procrastinate.readthedocs.io/en/main/howto/advanced/cron.html) | Any worker; the database avoids repeating | The latest one, if it is less than 10 minutes late |

Procrastinate is the model to follow: nothing else to deploy.

## Goals

- Enqueue each occurrence once, with any number of workers, and without a special process.
- Say what happens with missed runs, with a run that is still going, and when the clocks change.
- Change nothing for whoever does not use it.

**Not goals:** schedules that users create or edit at run time, a panel, and precision under a second.

## Proposal

```python
worker = Worker(db)

@worker.handles(CleanUp)
async def clean_up(task: CleanUp, run: Run) -> None: ...

worker.schedule("nightly-clean-up", CleanUp(), daily(time(3), zone="America/Mexico_City"))
worker.schedule("refresh-prices", RefreshPrices(), every(timedelta(minutes=15)))
```

**A schedule only enqueues.** Each occurrence is an ordinary task, so retries, `run.finish()`, `keep=`, failures that stay
visible and `retry()` work as they already do. The worker must also handle the kind, or `run()` fails.

### One document per schedule

`odeem_schedules` has a document for each name, with the date of its next occurrence. When it passes, any worker that declares
that schedule does this in one transaction:

1. Moves the date to the following occurrence, only if nobody else has moved it.
2. Enqueues the task.

Both happen or neither, so an occurrence is **enqueued exactly once**. Running it keeps the guarantee of every task: at least
once, up to its attempts.

- **It needs a replica set**, like `run.finish()`. A worker with schedules does not start without one. The rest of the
  package still works on a standalone server.
- It is the clock of the server that says whether the date has passed.
- A new schedule waits for its first occurrence: it does not run when it is deployed.
- `run.scheduled` gives the handler the date of its occurrence, and is `None` in other tasks. A report must use it instead of
  the current time, which changes with a retry.

### When it is not that simple

| Case | What happens |
| --- | --- |
| No worker was running | **The latest missed occurrence is enqueued, once.** With `late=timedelta(hours=1)`, only if it is no later than that |
| The previous one has not finished | The new one is skipped and logged. A failed one does not block |
| The clocks skip 02:30 | It runs at 03:30 that day |
| The clocks repeat 01:30 | It runs the first time only |
| The calendar changed in a new version | When a worker starts, it replaces a next date that has not passed yet. While old and new workers run together, an occurrence may follow either |
| The schedule was removed from the code | Nobody enqueues it. Its document stays, and can be deleted |

Skipping uses the `key` of the queue, with the name of the schedule. So two schedules of one kind do not block each other.

### Calendars

- `every(interval)`, of 10 seconds or more. It counts from a fixed date, so restarting does not move it and every worker
  agrees.
- `daily(at, zone=, days=)`, where `days` limits it to some days of the week.
- `monthly(day, at, zone=)`, with days 1 to 28, which every month has.
- **Any function that receives a date and returns the next one**, always the same for the same date. That is how to use cron
  expressions with a library such as `croniter`, without a dependency for everybody.

`zone=` is required. A default of UTC is wrong for most people who write "at 3", and nobody notices.

### What it asks of the worker

- It reads its schedules when it starts, sleeps until the nearest one, and looks again at least once a minute. Without
  schedules it asks nothing.
- It needs to find, insert and update in `odeem_schedules`. There are no indexes to create: the name is the `_id`.
- `TaskRecord` gains an optional field, `scheduled`.

## Alternatives

- **One permanent task that moves itself** instead of finishing. It was the first prototype, and needs no transaction. But a
  failed occurrence would either stop the schedule or disappear, and `keep=` would have nothing to keep. It also adds a
  condition to the query that every worker makes, used or not: 0.71 to 0.81 ms.
- **Without a transaction, with an identity made from the name and date:** a task that ends well is deleted, so a slow worker
  could add it again after it finished.
- **Choosing a leader:** more machinery, and a leader that has been replaced may not know it yet. The transaction is needed
  anyway.
- **Enqueueing every missed occurrence:** after a weekend stopped, a schedule of every minute would add 2,880 tasks. A handler
  that must cover each period can work it out from its own data.
- **Cron expressions as text in the package:** familiar, but it means a dependency or a parser of our own, and an error in
  one is only seen when it does not run.

## Evidence

A throwaway prototype on the real `odeem-tasks`, with MongoDB 6 and 8:

- Four processes with a schedule of every half second, one of them killed with `SIGKILL` every 0.7 s, 18 times: 29 and 28
  occurrences in a row, none repeated or missing.
- With 100 missed occurrences, one task. With the previous one unfinished, none, and the date moves on.
- `daily()` in 5 time zones, at 4 times and for 4 years: exactly one a day, also when the clocks change.
- **A process killed inside the transaction delays the occurrence about 70 s.** MongoDB keeps the abandoned transaction for
  [a minute by default](https://www.mongodb.com/docs/manual/reference/parameters/#mongodb-parameter-param.transactionLifetimeLimitSeconds),
  and the others get a conflict until then. Nothing is lost or repeated, and that transaction lasts about 5 ms.

**Performance.** Each occurrence costs 4.7 ms on MongoDB 8 and 5.2 ms on MongoDB 6, and each look at a schedule 0.8 and 1.1 ms.
Taking and running tasks does not change.

**Not checked:** changing the calendar with old and new workers together, a change of primary, and a commit whose
answer is lost. The implementation must have tests for them.

## Consequences

- One more collection, `odeem_schedules`.
- An occurrence can be late: by the time between two looks if another worker changed the calendar, or by a minute in the case
  above.
- A schedule that comes back to the code after months enqueues one occurrence at once, unless it has `late=`.

## To decide with the approval

1. **Missed occurrences:** the latest one always, or only with a limit by default, like the 10 minutes of Procrastinate.
   Recommended: always, because a nightly task that is silently skipped is worse than a late one.
2. **Cron expressions:** as a function of the user, or included. Recommended: a function.
