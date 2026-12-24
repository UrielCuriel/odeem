"""Ámbito de ejecución: qué base usa la tarea actual y hasta cuándo.

`OdeemContext` es configuración reutilizable y no guarda estado de activación. Cada activación
crea un `Scope`, que es el valor del `ContextVar` y conserva su propia vigencia.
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


class Scope:
    """Una activación concreta. Las tareas hijas heredan la referencia, no la vigencia."""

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

    def check(self) -> None:
        if not self.active:
            raise ExpiredContextError(
                "El ámbito ya se cerró; activa uno propio en esta tarea o espera la tarea "
                "dentro del bloque"
            )
        if self.session is not None and asyncio.current_task() is not self.owner:
            raise TransactionError("Sólo la tarea que abrió la transacción puede usarla")

    def collection(self, name: str) -> AsyncCollection[Document]:
        return self.context.database.get_collection(name, codec_options=CODEC)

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

    async def close(self, *, drain: bool) -> None:
        """Impide operaciones nuevas, cierra cursores y espera las que están en curso."""
        self.active = False
        for closer in list(self._closers):
            await closer()
        if drain:
            await self._idle.wait()


_active: ContextVar[Scope | None] = ContextVar("odeem.scope", default=None)


class OdeemContext:
    """Base de datos de destino. Se puede activar a la vez en varias tareas o anidada."""

    def __init__(self, database: AsyncDatabase[Any]) -> None:
        self.database = database

    def scope(self) -> Activation:
        """Activación de un solo uso, que además se cierra bien desde otra tarea."""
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
        # `self` es compartido, así que la activación se busca en el ámbito de la tarea.
        scope = _active.get()
        while scope is not None and not (
            scope.context is self and scope.active and scope.owner is asyncio.current_task()
        ):
            scope = scope.parent
        if scope is None:
            raise ScopeExitError(
                "El bloque se cerró desde otra tarea (p. ej. un generador abandonado); "
                "usa `async with contexto.scope()`"
            )
        await _exit(scope, kind is None)


class Activation:
    def __init__(self, context: OdeemContext) -> None:
        self._context = context
        self._scope: Scope | None = None

    async def __aenter__(self) -> OdeemContext:
        if self._scope is not None:
            raise ScopeExitError("Esta activación ya se usó; crea otra con scope()")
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
        raise TransactionError("No se puede cambiar de contexto dentro de una transacción")
    scope = Scope(context, parent)
    _active.set(scope)
    return scope


async def _exit(scope: Scope, drain: bool) -> None:
    try:
        await scope.close(drain=drain)
    finally:
        # Desde otra tarea la variable no contiene este ámbito y no hay nada que restaurar.
        current = _active.get()
        while current is not None and current is not scope:
            current = current.parent
        if current is scope:
            _active.set(scope.parent)


def current_scope() -> Scope:
    scope = _active.get()
    if scope is None:
        raise NoActiveContextError(
            "No hay contexto activo; usa `async with contexto:` o pasa `using=contexto`"
        )
    scope.check()
    return scope


@asynccontextmanager
async def operation(using: OdeemContext | None) -> AsyncGenerator[Scope]:
    """Resuelve el destino al ejecutar. `using` sólo suple la ausencia de ámbito."""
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
        raise ContextMismatchError("`using` no coincide con el ámbito activo")
    async with scope.track():
        yield scope


class transaction:  # noqa: N801 - se usa como `async with transaction():`
    """Transacción ligada a la tarea que la abre. Confirma al salir y aborta ante un error."""

    def __init__(self) -> None:
        self._scope: Scope | None = None
        self._tracking: Any = None

    async def __aenter__(self) -> None:
        parent = current_scope()
        if parent.session is not None:
            raise TransactionError("Las transacciones anidadas no se admiten")
        client = parent.context.database.client
        # Se comprueba antes de escribir: nunca se degrada a escrituras sueltas.
        hello = await client.admin.command("hello")
        if "setName" not in hello and hello.get("msg") != "isdbgrid":
            raise UnsupportedTransactionError(
                "MongoDB debe ser un replica set o un clúster fragmentado"
            )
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
        try:
            await _exit(scope, kind is None)
            if kind is None:
                try:
                    await session.commit_transaction()
                except PyMongoError as failure:
                    if failure.has_error_label("UnknownTransactionCommitResult"):
                        raise UnknownCommitResultError(
                            "MongoDB no confirmó si el commit se aplicó"
                        ) from failure
                    raise
        finally:
            try:
                # Aborta la transacción si sigue abierta.
                await session.end_session()
            finally:
                await self._tracking.__aexit__(None, None, None)
