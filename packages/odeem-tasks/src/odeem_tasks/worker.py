"""The process that runs tasks."""

from __future__ import annotations

import asyncio
import logging
import random
import signal
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from bson import ObjectId
from odeem import OdeemContext, transaction
from odeem.context import Document, current_scope
from odeem.errors import ContextMismatchError
from pymongo.errors import OperationFailure, PyMongoError
from pymongo.read_preferences import Primary

from .calendars import Calendar
from .common import ANSWER, LAST_ANSWER, LONGEST_WAIT, UNAUTHORIZED, between, is_set
from .errors import InvalidTaskError, TaskLostError, WorkerConfigurationError
from .indexes import check_indexes
from .runs import Queue, Taken, finish_in
from .schedules import Scheduler, declared
from .tasks import Task, kind_of, load_task

logger = logging.getLogger("odeem_tasks")

type Handler[T: Task] = Callable[[T, Run], Awaitable[None]]
type ErrorCallback = Callable[[Exception, Run], Awaitable[None]]
type Backoff = Callable[[int], timedelta]

_SETTLE_TRIES = 3
_CALLBACK = 10.0
_CANCELLING = 10.0


def default_backoff(attempt: int) -> timedelta:
    """Wait after a failed attempt: from 10 seconds, twice as much each time, up to an hour."""
    seconds = min(10 * 2 ** min(attempt - 1, 10), 3600)
    return timedelta(seconds=seconds * random.uniform(0.75, 1.25))


@dataclass(frozen=True, slots=True)
class _Registered:
    task: type[Task]
    function: Handler[Any]
    attempts: int
    timeout: timedelta | None
    keep: timedelta | None
    backoff: Backoff


class Run:
    """One attempt at a task. The handler receives it."""

    def __init__(
        self, queue: Queue, document: Document, attempts: int, keep: timedelta | None
    ) -> None:
        self.id: ObjectId = document["_id"]
        self.kind: str = document["kind"]
        self.attempt: int = document["attempt"]
        """From 1. A process that died also used one up."""
        self.attempts = attempts
        """How many this worker allows."""
        self.scheduled: datetime | None = document.get("scheduled")
        """The occurrence it is for, if a schedule enqueued it. It does not change in a retry."""
        self._token: str = document["token"]
        self._queue = queue
        self._keep = keep
        self._settling = asyncio.Event()
        self._renewals: asyncio.Task[None] | None = None
        self._lost = False
        self._finish_used = False
        self._finished = False
        self._finish_error: Exception | None = None

    def __repr__(self) -> str:
        return f"Run(kind={self.kind!r}, id={self.id}, attempt={self.attempt})"

    @asynccontextmanager
    async def finish(self) -> AsyncGenerator[None]:
        """A transaction that also finishes the task: both things happen, or neither.

        It covers only what is written inside, and can be used once. It needs a replica set.
        """
        if self._finish_used:
            raise InvalidTaskError(f"{self.kind}: run.finish() can only be used once")
        if current_scope().context is not self._queue.context:
            raise ContextMismatchError("run.finish() belongs to the context of the worker")
        self._finish_used = True
        try:
            # A renewal in the middle would make MongoDB abort the transaction.
            await self._stop_renewing()
            if not await self._queue.renew(self.id, self._token, ANSWER):
                raise self._lose()
            async with transaction():
                # First, so that nobody can take the task from here on.
                if not await finish_in(current_scope(), self.id, self._token, self._keep):
                    raise self._lose()
                yield
            self._finished = True
        except Exception as error:
            self._finish_error = error
            raise

    def _lose(self) -> TaskLostError:
        self._lost = True
        return TaskLostError(f"{self.kind}: {self.id} no longer belongs to this run")

    async def _stop_renewing(self) -> None:
        """Waits for the one that may be on its way: cancelling it would not stop the server."""
        self._settling.set()
        if self._renewals is not None:
            await asyncio.wait([self._renewals])

    async def _keep_renewing(self, body: asyncio.Task[None]) -> None:
        every = self._queue.lease.total_seconds() / 3
        while not await is_set(self._settling, every):
            try:
                if not await self._queue.renew(self.id, self._token, every):
                    self._lost = True
                    body.cancel()
                    return
            except PyMongoError as error:
                # It is still ours until another one takes it.
                logger.warning("%r could not be renewed: %s", self, type(error).__name__)


class Worker:
    """Takes the tasks of the kinds it handles and runs them, several at a time.

    Its client must ask for `w=majority` and read from the primary.
    """

    def __init__(
        self,
        context: OdeemContext,
        *,
        concurrency: int = 10,
        poll: timedelta = timedelta(seconds=1),
        lease: timedelta = timedelta(minutes=1),
        grace: timedelta = timedelta(seconds=30),
        on_error: ErrorCallback | None = None,
    ) -> None:
        """`poll` is how often it asks when there is nothing. `lease` is how long a task waits for
        a worker that died. `grace` is how long running tasks have to end when it stops.
        """
        if not 1 <= concurrency <= 1000:
            raise InvalidTaskError("concurrency= goes from 1 to 1000")
        between("poll", poll, timedelta(milliseconds=50), timedelta(hours=1))
        between("lease", lease, timedelta(seconds=1), timedelta(hours=1))
        between("grace", grace, timedelta(0), timedelta(hours=1))
        self._context = context
        self._concurrency = concurrency
        self._poll = poll.total_seconds()
        self._grace = grace.total_seconds()
        self._on_error = on_error
        self._queue = Queue(context, lease)
        self._handlers: dict[str, _Registered] = {}
        self._running: dict[asyncio.Task[None], tuple[Run, asyncio.Task[None]]] = {}
        self._stopping = asyncio.Event()
        self._room = asyncio.Event()
        self._scheduler = Scheduler(context, self._stopping)
        self._active = False

    def handles[T: Task](
        self,
        task: type[T],
        *,
        attempts: int = 5,
        timeout: timedelta | None = None,
        keep: timedelta | None = None,
        backoff: Backoff = default_backoff,
    ) -> Callable[[Handler[T]], Handler[T]]:
        """Register the function that runs a kind of task.

        With `attempts=1` it starts at most once. `keep` stores what ended well for that time,
        instead of deleting it. `backoff` gives the wait after each failed attempt.
        """
        kind = kind_of(task)
        if not 1 <= attempts <= 1000:
            raise InvalidTaskError(f"{kind}: attempts= goes from 1 to 1000")
        if timeout is not None:
            between("timeout", timeout, timedelta(milliseconds=1), timedelta(days=1))
        if keep is not None:
            between("keep", keep, timedelta(0), timedelta(days=3650))

        def register(function: Handler[T]) -> Handler[T]:
            if kind in self._handlers:
                raise InvalidTaskError(f"{kind}: this worker already has a handler for the kind")
            self._handlers[kind] = _Registered(task, function, attempts, timeout, keep, backoff)
            return function

        return register

    def schedule(
        self,
        name: str,
        task: Task,
        calendar: Calendar,
        *,
        version: int = 1,
        late: timedelta | None = None,
    ) -> None:
        """Enqueue `task` at each occurrence of the calendar, once among all the workers.

        `calendar` is `every()`, `daily()`, `monthly()` or a function that receives a date and
        returns the next one. Raise `version` when you change the calendar, the task or its data.
        After a stop only the latest missed occurrence is enqueued, and with `late` only if it is
        no later than that. It needs a replica set.
        """
        self._scheduler.add(declared(name, task, calendar, version, late))

    def stop(self) -> None:
        """Take no more tasks, and end `run()` once the running ones do or `grace` passes."""
        self._stopping.set()
        self._room.set()

    async def run(self, *, until_idle: bool = False) -> None:
        """Run tasks until `stop()`, `SIGTERM` or `SIGINT`.

        `until_idle` also ends when no task can be taken, for example in a test. It does not wait
        for the delayed ones, and looks at the schedules once, when it starts.
        """
        if self._active:
            raise InvalidTaskError("This worker is already running")
        if not self._handlers:
            raise InvalidTaskError("This worker handles no task; register one with handles()")
        self._scheduler.check_kinds(self._handlers)
        self._active = True
        self._stopping.clear()
        grace = 0.0
        signals: list[signal.Signals] = []
        try:
            _check_client(self._context)
            async with self._context.scope():
                await check_indexes(self._context)
            await self._scheduler.prepare()
            signals = self._listen()
            if until_idle:
                await self._scheduler.look_once()
            else:
                self._scheduler.start(self._schedule_ended)
            await self._take_tasks(until_idle)
            grace = self._grace
        finally:
            try:
                await self._end_running(grace)
            finally:
                try:
                    await self._scheduler.end()
                finally:
                    for number in signals:
                        asyncio.get_running_loop().remove_signal_handler(number)
                    self._active = False

    def _schedule_ended(self, following: asyncio.Task[None]) -> None:
        if not following.cancelled() and following.exception() is not None:
            self.stop()  # `run()` raises it at the end.

    def _listen(self) -> list[signal.Signals]:
        added = []
        for number in (signal.SIGTERM, signal.SIGINT):
            try:
                asyncio.get_running_loop().add_signal_handler(number, self.stop)
            except NotImplementedError, RuntimeError, ValueError:
                continue  # Windows, or not the main thread: only stop() is left.
            added.append(number)
        return added

    async def _take_tasks(self, until_idle: bool) -> None:
        attempts = {kind: h.attempts for kind, h in self._handlers.items()}
        errors = 0
        while not self._stopping.is_set():
            self._room.clear()
            free = self._concurrency - len(self._running)
            if not free:
                await self._room.wait()
                continue
            try:
                taken = await self._unless_stopped(self._queue.take(attempts, free, ANSWER))
            except PyMongoError as error:
                if isinstance(error, OperationFailure) and error.code == UNAUTHORIZED:
                    raise  # Waiting does not fix it.
                errors += 1
                logger.warning("No task could be taken: %s", type(error).__name__)
                wait = min(self._poll * 2 ** min(errors, 10), LONGEST_WAIT)
                await is_set(self._stopping, wait * random.uniform(0.5, 1))
                continue
            if taken is None:
                return
            errors = 0
            for document in taken.documents:
                self._start(document)
            if taken.seen:
                continue
            if not until_idle:
                await is_set(self._stopping, self._poll)
            elif self._running:
                await self._room.wait()
            else:
                return

    async def _unless_stopped(self, taking: Coroutine[Any, Any, Taken]) -> Taken | None:
        """Do not hold up the end of the worker because MongoDB does not answer."""
        answer = asyncio.create_task(taking)
        stopped = asyncio.create_task(self._stopping.wait())
        try:
            await asyncio.wait([answer, stopped], return_when=asyncio.FIRST_COMPLETED)
            if not answer.done():
                await asyncio.wait([answer], timeout=LAST_ANSWER)
            return await answer if answer.done() else None
        finally:
            answer.cancel()  # What it had taken, if anything, expires.
            stopped.cancel()

    def _start(self, document: Document) -> None:
        handler = self._handlers[document["kind"]]
        run = Run(self._queue, document, handler.attempts, handler.keep)
        body = asyncio.create_task(self._call(handler, document.get("data"), run))
        run._renewals = asyncio.create_task(run._keep_renewing(body))
        whole = asyncio.create_task(self._settle(handler, run, body))
        self._running[whole] = (run, body)
        whole.add_done_callback(self._ended)

    def _ended(self, whole: asyncio.Task[None]) -> None:
        self._running.pop(whole, None)
        self._room.set()
        if not whole.cancelled() and (error := whole.exception()) is not None:
            logger.error("A task could not be settled: %s", type(error).__name__)

    async def _call(self, handler: _Registered, data: Any, run: Run) -> None:
        async with self._context.scope():
            task = load_task(handler.task, data)
            limit = None if handler.timeout is None else handler.timeout.total_seconds()
            async with asyncio.timeout(limit):
                await handler.function(task, run)

    async def _settle(self, handler: _Registered, run: Run, body: asyncio.Task[None]) -> None:
        """Wait for the handler and store how it ended."""
        await asyncio.wait([body])
        await run._stop_renewing()
        error: BaseException | None
        error = asyncio.CancelledError() if body.cancelled() else body.exception()
        if run._finished:
            if error is not None:
                logger.warning("%r had finished before %s", run, type(error).__name__)
            return
        if run._lost:
            logger.warning("%r was taken by another worker, or cancelled", run)
            return
        if error is None and run._finish_used:
            error = run._finish_error or asyncio.CancelledError()
        if error is None:
            await self._write(run, lambda: self._finish(run))
            return

        name = type(error).__name__
        if run.attempt >= handler.attempts:
            logger.error("%r failed for good: %s", run, name)
            await self._write(run, lambda: self._queue.fail(run.id, run._token, name, ANSWER))
        else:
            wait = timedelta(0)
            if not (self._stopping.is_set() and isinstance(error, asyncio.CancelledError)):
                wait = self._wait_after(handler, run)
            logger.warning("%r failed and will be retried: %s", run, name)
            await self._write(
                run, lambda: self._queue.put_back(run.id, run._token, name, wait, ANSWER)
            )
        if isinstance(error, Exception):
            await self._report(error, run)

    def _finish(self, run: Run) -> Awaitable[bool]:
        return self._queue.finish(run.id, run._token, run._keep, ANSWER)

    def _wait_after(self, handler: _Registered, run: Run) -> timedelta:
        try:
            return max(handler.backoff(run.attempt), timedelta(0))
        except Exception as error:
            logger.error("backoff= of %s failed: %s", run.kind, type(error).__name__)
            return default_backoff(run.attempt)

    async def _write(self, run: Run, send: Callable[[], Awaitable[bool]]) -> None:
        """Store the end of a run. Without an answer, the task expires and is taken again."""
        for attempt in range(_SETTLE_TRIES):
            try:
                if not await send():
                    # Either a call without an answer did it, or the task is no longer ours.
                    logger.warning("%r has an unknown outcome: it is no longer of this run", run)
                return
            except PyMongoError as error:
                logger.warning("%r could not be settled: %s", run, type(error).__name__)
                await is_set(self._stopping, 0.2 * 2**attempt)
        logger.error("%r has an unknown outcome: it could not be stored", run)

    async def _report(self, error: Exception, run: Run) -> None:
        if self._on_error is None:
            return
        callback = asyncio.ensure_future(self._on_error(error, run))
        done, _ = await asyncio.wait([callback], timeout=_CALLBACK)
        if not done:
            callback.cancel()
            logger.error("on_error= took too long for %r", run)
        elif callback.cancelled() or (failure := callback.exception()) is None:
            return
        else:
            logger.error("on_error= failed for %r: %s", run, type(failure).__name__)

    async def _end_running(self, grace: float) -> None:
        """Wait for the running tasks, which are still renewed, and cancel those that remain."""
        self._stopping.set()
        if self._running and grace:
            await asyncio.wait(list(self._running), timeout=grace)
        for _, body in self._running.values():
            body.cancel()
        if self._running:
            await asyncio.wait(list(self._running), timeout=_CANCELLING)
        left = dict(self._running)
        for whole, (run, body) in left.items():
            # A handler that goes on keeps its task, which is no longer renewed and expires.
            why = "MongoDB did not answer" if body.done() else "it ignored being cancelled"
            logger.error("%r was left to expire: %s", run, why)
            run._settling.set()
            whole.cancel()
        if left:
            await asyncio.wait(left, timeout=1)


def _check_client(context: OdeemContext) -> None:
    client = context.database.client
    if client.write_concern.document.get("w") != "majority":
        raise WorkerConfigurationError(
            "The client of a worker must ask for majority explicitly: add w=majority to its URL"
        )
    if not isinstance(client.read_preference, Primary):
        raise WorkerConfigurationError("The client of a worker must read from the primary")
