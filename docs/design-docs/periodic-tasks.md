---
title: Periodic tasks
description: "Schedules that enqueue tasks, in the odeem-tasks package"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: Implemented
tags:
  - tasks
---

# Periodic tasks

- The second design that [Background tasks](tasks.md) left pending when it was approved (2026-12-31)
- Revised the same day after a review in its pull request: versions, recorded outcome, overlap and calendars
- Approved by Uriel (2026-12-31)

## Problem

An application must clean up every night or send a summary on Mondays. With `odeem-tasks` alone it needs an external
cron that enqueues, which is one more thing to deploy and watch. Putting a timer in each worker is not enough: with
three workers the summary is sent three times, and if none is running at that moment it is never sent.

### What exists

| | Who decides that it is time | Runs missed while nothing was running |
| --- | --- | --- |
| [Celery beat](https://docs.celeryq.dev/en/main/userguide/periodic-tasks.html) | One separate process. With two, tasks are duplicated | Its guide does not say |
| [Procrastinate](https://procrastinate.readthedocs.io/en/main/howto/advanced/cron.html) | Any worker; the database avoids repeating | The latest one, if it is less than 10 minutes late |

Procrastinate is the model to follow: nothing else to deploy.

## Goals

- Never enqueue an occurrence twice, with any number of workers, and without a special process.
- Say what happens with missed runs, with a run that is still going, and when the clocks change.
- Change nothing for whoever does not use it.

**Not goals:** schedules that users create or edit at run time, a panel, and precision under a second.

## Proposal

```python
worker = Worker(db)

@worker.handles(CleanUp)
async def clean_up(task: CleanUp, run: Run) -> None: ...

worker.schedule("nightly-clean-up", CleanUp(), daily(time(3), zone="America/Mexico_City"))
worker.schedule("refresh-prices", RefreshPrices(), every(timedelta(minutes=15)), version=2)
```

**A schedule only enqueues.** Each occurrence is an ordinary task, so retries, `run.finish()`, `keep=`, failures that
stay visible and `retry()` work as they already do. The worker must also handle the kind, or `run()` fails.

### One document per schedule

`odeem_schedules` has a document for each name, with its version, the date of its next occurrence, and what happened
with the last one. When that date passes, any worker that declares the schedule:

1. Reads the document together with the time of the server, and works out the latest occurrence that is not after that
   time, and the one that follows it.
2. In one transaction, moves the date to the following one, only if the version and the date are still the same, and
   either enqueues the task or records why not.

So **an occurrence is enqueued at most once, and the date never passes one without a record**: `enqueued`, `late` or
`overlap`, with its date, its task and the first missed date if there were several. Running the task keeps the guarantee
of every task: at least once, up to its attempts.

- An occurrence that comes due during the transaction is left for the next look. None is considered again.
- **If the commit is not confirmed**, nothing is repeated on its own. The worker looks at the document again: either the
  date moved, or the same conditional transaction is tried.
- **It needs a replica set**, like `run.finish()`, and a worker with schedules does not start without one. The worker
  already requires `w=majority` and reading from the primary. The rest of the package still works on a standalone
  server.
- A new schedule waits for its first occurrence: it does not run when it is deployed.
- The date of the occurrence is stored with the task when it is enqueued, and the handler has it in `run.scheduled`,
  which is `None` in other tasks. A report must use it instead of the current time, which changes with a retry.

### Changing a schedule

The name is the identity of the schedule. **A change of calendar, task or data needs a higher `version=`**, which is 1
by default.

- The first worker that starts with the higher version replaces the definition, once. An occurrence that was already due
  is kept, and enqueued with the new definition. Otherwise, the next date is the first of the new calendar.
- **A worker with a lower version leaves the schedule alone.** Old workers can run or restart during a deployment
  without bringing the old calendar back.
- The same version with another definition is an error when the worker starts, so nobody forgets to raise it. The kind,
  the data and the text of the calendar are compared. A function has no text that can be trusted, so a change inside it
  is not noticed.
- **Going back to old code stops the schedule** until its version is raised or its document deleted. A worker with a
  lower version warns when it starts, and logs an error if an occurrence is more than a minute late and nobody has moved
  it.
- A schedule removed from the code stays as a document that nobody moves. If it comes back with its version, it enqueues
  one occurrence at once, unless it has `late=`. If the document was deleted, it is a new schedule.

### When it is not that simple

| Case | What happens |
| --- | --- |
| No worker was running | **The latest missed occurrence is enqueued, once.** With `late=timedelta(hours=1)`, only if it is an hour late or less |
| The task of the last one enqueued has not finished | The new occurrence is skipped, and recorded as `overlap`. A failed or cancelled one does not block |
| The clocks skip 02:30 | It runs that day as much later as they skipped: at 03:30, or at 03:00 where they move half an hour |
| The clocks repeat 01:30 | It runs the first time only |
| The country skips a whole day | There is no occurrence that day |

- The overlap is checked with the identity of the last task, inside the transaction, and not with a `key`. So the keys
  of the application cannot block a schedule, two schedules of one kind do not block each other, and it works when a new
  version changes the kind. Using `retry()` on an older occurrence is a decision of a person, and can overlap.
- `late=` goes from a minute to a year. It compares the clock of the server with the date of the latest occurrence.
- Missed occurrences are never all enqueued. A report for each period must work out in its own data which ones are
  missing.

### Calendars

- `every(interval)`, of 10 seconds or more. It counts from 1970 in UTC, so restarting does not move it and every worker
  agrees.
- `daily(at, zone=, days=)`, where `days` limits it to some days of the week. They are the days of the calendar in that
  zone.
- `monthly(day, at, zone=)`, with days 1 to 28, which every month has.
- **A function that receives a date and returns the next one.** That is how to use cron expressions with a library such
  as `croniter`, without a dependency for everybody. It must be fast and give the same answer for the same date. Dates
  are in UTC and rounded to the millisecond, as BSON stores them.

A date without a time zone, or not later than the one received, is an error. To find the latest missed occurrence, the
worker does not go through all of them: it asks from 1 second ago, then 2, then 4, until it finds one. A calendar that
needs more than 1,000 calls is an error.

**An error in a calendar never moves the date.** When a worker starts it is raised. Later it is logged and tried again
within a minute, and the other schedules and tasks go on.

`zone=` is required. A default of UTC is wrong for most people who write "at 3", and nobody notices. The rules of the
zones come from the system or from `tzdata`: workers should have the same version. A next date already stored is not
recalculated when they change, so one occurrence may keep the old time.

### What it asks of the worker

- It reads its schedules when it starts, sleeps until the nearest one, and looks again at least once a minute. Without
  schedules it asks nothing.
- This is apart from running tasks: it does not use a place of `concurrency=`, and tasks go on if a schedule fails. If
  MongoDB does not answer or there is a conflict, it waits longer each time, up to a minute.
- It needs to find, insert and update in `odeem_schedules`, and to insert in `odeem_tasks`. There are no indexes to
  create: the name is the `_id`. Names
  have up to 100 characters.
- `ScheduleRecord` is a normal model, so whatever is late or that nobody runs can be queried. It has a hash of the
  definition, not the data of the task.
- `TaskRecord` gains an optional field, `scheduled`.
- `run(until_idle=True)` looks at the schedules once, when it starts.

## Alternatives

- **One permanent task that moves itself** instead of finishing. It was the first prototype, and needs no transaction.
  But a failed occurrence would either stop the schedule or disappear, and `keep=` would have nothing to keep. It also
  adds a condition to the query that every worker makes, used or not: 0.71 to 0.81 ms.
- **Without a transaction, with an identity made from the name and date:** a task that ends well is deleted, so a slow
  worker could add it again after it finished.
- **Choosing a leader:** more machinery, and a leader that has been replaced may not know it yet. The transaction is
  needed anyway.
- **Enqueueing every missed occurrence:** after a weekend stopped, a schedule of every minute would add 2,880 tasks. A
  handler that must cover each period can work it out from its own data.
- **The last worker to start decides the calendar**, without versions. It was the first proposal: an old worker that
  restarts brings back the old calendar, or the old task.
- **Cron expressions as text in the package:** familiar, but it means a dependency or a parser of our own, and an error
  in one is only seen when it does not run.

## Performance

`benchmarks/tasks.py`, with MongoDB 8.3 on the same machine:

| | Time |
| --- | --- |
| Look at a schedule, once a minute or at its date | 0.89 ms |
| Look, move the date and enqueue, for each occurrence | 5.60 ms |
| Idle worker without schedules, or with 10 | 0.24 and 0.25 % of a CPU |

Enqueueing, taking and running tasks costs the same as before.

## Evidence

`packages/odeem-tasks/tests/test_calendars.py` and `test_schedules.py`, the second against MongoDB 6, 7 and 8:

- Exact dates in UTC when the clocks skip an hour or half, repeat an hour, or skip a day (Samoa, 30 December 2011). One a
  day for 8 years in 4 zones.
- The search of the latest occurrence gives the same as going through all, and after 20 years stopped needs fewer than 10
  calls with a schedule of every 10 seconds.
- 12 workers looking at once, 20 workers of two versions starting at once, and processes killed with `SIGKILL`: no date
  enqueued twice.
- Commits whose answer is lost, one or several in a row.
- Cancelling the last task while the next occurrence is decided, a new version that changes the kind, a schedule
  deleted and declared again, and a calendar that fails while another goes on.

Two scripts need another kind of server, so they are not in the tests:

- `research/tasks/schedules.py`: 4 workers and a schedule of every 0.2 s on a replica set of three, with a change of
  primary and another one stopped. No date was enqueued twice, and the longest gap was 3 s.
- `research/tasks/privileges.py`: the privileges in the guide, one by one.

**A process killed inside the transaction delays the occurrence about 70 s**, measured with the prototype. MongoDB keeps the
abandoned transaction for a minute by default (`transactionLifetimeLimitSeconds`), and the others get a conflict until
then. A commit that never reached the server does the same. Nothing is lost or repeated.

**Not checked:** sharded clusters, which stay out of what is supported for now, and workers with different versions of
`tzdata`.

## Consequences

- One more collection, `odeem_schedules`.
- An occurrence can be late: about 70 s if a process dies in the middle of its transaction, or up to a minute if a new
  version changed the calendar while other workers slept.
- Changing a schedule means raising its version.

## Decided with the approval

1. After a stop, the latest missed occurrence is always enqueued, unless the schedule has `late=`. A nightly task that is
   silently skipped is worse than a late one.
2. Cron expressions are used through a function, and are not included.
