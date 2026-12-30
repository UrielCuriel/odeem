"""Execution scope: which database the current task uses, and for how long.

`OdeemContext` is reusable configuration and holds no activation state. Each activation creates
a `Scope`, which is the value of the `ContextVar` and tracks its own lifetime.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from types import TracebackType
from typing import Any, Self

from bson.binary import UuidRepresentation
from bson.codec_options import CodecOptions
from bson.raw_bson import RawBSONDocument
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from .errors import (
    ContextMismatchError,
    ExpiredContextError,
    NoActiveContextError,
    ScopeExitError,
    TransactionError,
    UnknownCommitResultError,
    UnsupportedTransactionError,
)

type Document = dict[str, Any]

CODEC: CodecOptions[Document] = CodecOptions(
    tz_aware=True, uuid_representation=UuidRepresentation.STANDARD
)
RAW: CodecOptions[RawBSONDocument] = CodecOptions(
    document_class=RawBSONDocument,
    tz_aware=True,
    uuid_representation=UuidRepresentation.STANDARD,
)
"""Leaves documents as MongoDB sent them, to remember many of them in little memory."""


class Scope:
    """A single activation. Child tasks inherit the reference, not its lifetime."""

    def __init__(
        self, context: OdeemContext, parent: Scope | None, session: AsyncClientSession | None = None
    ) -> None:
        self.context = context
        self.parent = parent
        self.session = session
        self.owner = asyncio.current_task()
        self.active = True
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._closers: set[Callable[[], Awaitable[None]]] = set()
        self._undo: list[Callable[[], None]] = []

    def check(self) -> None:
        if not self.active:
            raise ExpiredContextError(
                "The scope is already closed; activate one in this task, or await the task "
                "inside the block"
            )
        if self.session is not None and asyncio.current_task() is not self.owner:
            raise TransactionError("Only the task that opened the transaction can use it")

    def collection(self, name: str) -> AsyncCollection[Document]:
        return self.context.database.get_collection(name, codec_options=CODEC)

    def raw_collection(self, name: str) -> AsyncCollection[RawBSONDocument]:
        return self.context.database.get_collection(name, codec_options=RAW)

    @asynccontextmanager
    async def track(self) -> AsyncGenerator[None]:
        self._running += 1
        self._idle.clear()
        try:
            yield
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    def on_close(self, closer: Callable[[], Awaitable[None]]) -> Callable[[], None]:
        self._closers.add(closer)
        return lambda: self._closers.discard(closer)

    def on_abort(self, undo: Callable[[], None]) -> None:
        """Register in-memory state to restore if the transaction does not commit."""
        if self.session is not None:
            self._undo.append(undo)

    def rollback(self) -> None:
        while self._undo:
            self._undo.pop()()

    async def close(self, *, drain: bool) -> None:
        """Refuse new operations, close cursors and wait for the running ones.

        A cursor that fails to close does not prevent the rest; its error is raised at the end.
        """
        self.active = False
        errors: list[Exception] = []
        for closer in list(self._closers):
            try:
                await closer()
            except Exception as error:
                errors.append(error)
        if drain:
            await self._idle.wait()
        if errors:
            if len(errors) > 1:
                errors[0].add_note(f"{len(errors) - 1} more cursors failed to close")
            raise errors[0]


_active: ContextVar[Scope | None] = ContextVar("odeem.scope", default=None)


class OdeemContext:
    """Target database. It can be active in several tasks at once, or nested."""

    def __init__(self, database: AsyncDatabase[Any]) -> None:
        self.database = database

    def scope(self) -> Activation:
        """Single-use activation that also closes correctly from another task."""
        return Activation(self)

    async def __aenter__(self) -> Self:
        _enter(self)
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        # `self` is shared, so the activation is looked up in the scope of this task.
        scope = _active.get()
        while scope is not None and not (
            scope.context is self and scope.active and scope.owner is asyncio.current_task()
        ):
            scope = scope.parent
        if scope is None:
            raise ScopeExitError(
                "The block was closed from another task (e.g. an abandoned generator); "
                "use `async with context.scope()`"
            )
        await _exit(scope, kind is None)


class Activation:
    def __init__(self, context: OdeemContext) -> None:
        self._context = context
        self._scope: Scope | None = None

    async def __aenter__(self) -> OdeemContext:
        if self._scope is not None:
            raise ScopeExitError(
                "This activation was already used; create another one with scope()"
            )
        self._scope = _enter(self._context)
        return self._context

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        assert self._scope is not None
        await _exit(self._scope, kind is None)


def _enter(context: OdeemContext) -> Scope:
    parent = _active.get()
    if parent is not None and parent.active and parent.session is not None:
        raise TransactionError("Cannot switch contexts inside a transaction")
    scope = Scope(context, parent)
    _active.set(scope)
    return scope


async def _exit(scope: Scope, drain: bool) -> None:
    try:
        await scope.close(drain=drain)
    finally:
        # From another task the variable does not hold this scope: nothing to restore.
        current = _active.get()
        while current is not None and current is not scope:
            current = current.parent
        if current is scope:
            _active.set(scope.parent)


def current_scope() -> Scope:
    scope = _active.get()
    if scope is None:
        raise NoActiveContextError(
            "No active context; use `async with context:` or pass `using=context`"
        )
    scope.check()
    return scope


@asynccontextmanager
async def operation(using: OdeemContext | None) -> AsyncGenerator[Scope]:
    """Resolve the target at execution time. `using` only covers a missing scope."""
    if using is not None and _active.get() is None:
        scope = Scope(using, None)
        try:
            async with scope.track():
                yield scope
        finally:
            await scope.close(drain=False)
        return
    scope = current_scope()
    if using is not None and scope.context is not using:
        raise ContextMismatchError("`using` does not match the active scope")
    async with scope.track():
        yield scope


class transaction:  # noqa: N801 - used as `async with transaction():`
    """Transaction bound to the task that opens it. Commits on exit, aborts on error."""

    def __init__(self) -> None:
        self._scope: Scope | None = None
        self._tracking: Any = None

    async def __aenter__(self) -> None:
        parent = current_scope()
        if parent.session is not None:
            raise TransactionError("Nested transactions are not supported")
        client = parent.context.database.client
        # Checked before writing: never degrade to non-transactional writes.
        hello = await client.admin.command("hello")
        if "setName" not in hello and hello.get("msg") != "isdbgrid":
            raise UnsupportedTransactionError("MongoDB must be a replica set or a sharded cluster")
        self._tracking = parent.track()
        await self._tracking.__aenter__()
        session = client.start_session()
        try:
            await session.start_transaction()
        except BaseException:
            await session.end_session()
            await self._tracking.__aexit__(None, None, None)
            raise
        self._scope = Scope(parent.context, parent, session)
        _active.set(self._scope)

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        scope = self._scope
        assert scope is not None and scope.session is not None
        session = scope.session
        committed = False
        try:
            await _exit(scope, kind is None)
            if kind is None:
                try:
                    await session.commit_transaction()
                    committed = True
                except PyMongoError as failure:
                    if failure.has_error_label("UnknownTransactionCommitResult"):
                        raise UnknownCommitResultError(
                            "MongoDB did not confirm whether the commit was applied"
                        ) from failure
                    raise
        finally:
            if not committed:
                scope.rollback()
            try:
                # Aborts the transaction if it is still open.
                await session.end_session()
            finally:
                await self._tracking.__aexit__(None, None, None)
