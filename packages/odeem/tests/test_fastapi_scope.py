"""R3: activación por petición, lifespan y respuesta en streaming."""

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.responses import StreamingResponse
from httpx import ASGITransport, AsyncClient
from models import Tag
from odeem import OdeemContext
from odeem.context import _active
from odeem.errors import NoActiveContextError


async def test_scope_per_request_and_streaming(db: OdeemContext) -> None:
    async def activate() -> AsyncIterator[None]:
        async with db.scope():
            yield

    app = FastAPI()

    @app.get("/count", dependencies=[Depends(activate)])
    async def count() -> int:
        return await Tag.find().count()

    @app.get("/stream")
    async def stream(_: Annotated[None, Depends(activate)]) -> StreamingResponse:
        async def body() -> AsyncIterator[str]:
            async with Tag.find().sort(Tag.id.asc()).stream() as rows:
                async for row in rows:
                    yield row.id

        return StreamingResponse(body())

    @app.get("/unscoped")
    async def unscoped() -> str:
        try:
            await Tag.find().count()
        except NoActiveContextError:
            return "sin contexto"
        return "con contexto"

    async with db:
        for key in "abc":
            await Tag.insert(Tag(id=key, label=key))

    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:
        counts = await asyncio.gather(*(http.get("/count") for _ in range(5)))
        assert [c.json() for c in counts] == [3] * 5
        assert (await http.get("/stream")).text == "abc"
        assert (await http.get("/unscoped")).json() == "sin contexto"
    assert _active.get() is None


async def test_lifespan_task_does_not_activate_requests(db: OdeemContext) -> None:
    """Los servidores ASGI ejecutan lifespan en su propia tarea."""
    ready, stop = asyncio.Event(), asyncio.Event()

    async def lifespan() -> None:
        async with db:
            ready.set()
            await stop.wait()

    task = asyncio.create_task(lifespan())
    await ready.wait()
    assert _active.get() is None
    stop.set()
    await task
