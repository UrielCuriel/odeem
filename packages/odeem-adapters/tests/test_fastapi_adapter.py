"""P5: adapter for FastAPI."""

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from typing import Annotated

import pytest
from fastapi import APIRouter, BackgroundTasks, FastAPI, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from httpx import ASGITransport, AsyncClient
from models import Tag
from odeem import Contract, OdeemContext, Page
from odeem.context import _active
from odeem.errors import ExpiredContextError, NoActiveContextError, RevisionConflictError
from odeem_adapters.fastapi import activate, add_error_handlers, query
from odeem_filters import PagedFilters, filter_by, sort_by


class TagPublic(Contract[Tag]):
    id: str
    label: str


class TagFilters(PagedFilters[Tag]):
    label = filter_by(Tag.label.eq)
    sort = sort_by(Tag.id.asc(), Tag.id.desc())


def client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app), base_url="http://test")


def test_the_packages_are_independent() -> None:
    """Nothing imports a framework unless its module is imported."""
    code = (
        "import sys, odeem; assert not {'fastapi', 'starlette', 'odeem_filters'} & {*sys.modules};"
        "import odeem_adapters; assert 'fastapi' not in sys.modules;"
        "import odeem_adapters.fastapi; assert 'odeem_filters' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


async def test_scope_lasts_until_the_response_ends(db: OdeemContext) -> None:
    app = FastAPI(dependencies=[activate(db)])
    seen: list[int] = []
    detached: list[asyncio.Task[int]] = []

    @app.get("/tags", response_model=Page[TagPublic])
    async def tags(filters: Annotated[TagFilters, Query()]) -> Page[TagPublic]:
        return await filters.page(Tag.find().select(TagPublic))

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        async def body() -> AsyncIterator[str]:
            async with Tag.find().sort(Tag.id.asc()).stream() as rows:
                async for row in rows:
                    yield row.id

        return StreamingResponse(body())

    @app.get("/background")
    async def background(tasks: BackgroundTasks) -> None:
        async def work() -> None:
            seen.append(await Tag.find().count())

        tasks.add_task(work)

    @app.get("/detached")
    async def leave_task() -> None:
        async def work() -> int:
            await asyncio.sleep(0.05)
            return await Tag.find().count()

        detached.append(asyncio.create_task(work()))

    async with db:
        for key in "abc":
            await Tag.insert(Tag(id=key, label="x"))
    async with client(app) as http:
        pages = await asyncio.gather(
            *(http.get("/tags", params={"where": '{"label": "x"}', "size": 2}) for _ in range(5))
        )
        assert all([t["id"] for t in p.json()["items"]] == ["a", "b"] for p in pages)
        assert (await http.get("/stream")).text == "abc"
        await http.get("/background")
        assert seen == [3]
        await http.get("/detached")
        with pytest.raises(ExpiredContextError):
            await detached[0]
    assert _active.get() is None


async def test_context_chosen_by_a_dependency(db: OdeemContext, db_b: OdeemContext) -> None:
    async def tenant(x_tenant: Annotated[str, Header()]) -> OdeemContext:
        if x_tenant not in ("a", "b"):
            raise HTTPException(403)
        return db if x_tenant == "a" else db_b

    app = FastAPI()

    @app.get("/count", dependencies=[activate(tenant)])
    async def count() -> int:
        return await Tag.find().count()

    async with db:
        await Tag.insert(Tag(id="a", label="x"))
    async with client(app) as http:
        found = await asyncio.gather(*(http.get("/count", headers={"x-tenant": t}) for t in "abab"))
        assert [f.json() for f in found] == [1, 0, 1, 0]
        assert (await http.get("/count", headers={"x-tenant": "c"})).status_code == 403
        assert (await http.get("/count")).status_code == 422
        assert "x-tenant" in str((await http.get("/openapi.json")).json())


async def test_query_routes(db: OdeemContext) -> None:
    app = FastAPI(dependencies=[activate(db)])
    add_error_handlers(app)
    router = APIRouter(prefix="/v1")

    @query(app, "/tags")
    @query(router, "/tags", tags=["v1"])
    async def tags(filters: TagFilters) -> Page[TagPublic]:
        return await filters.page(Tag.find().select(TagPublic))

    @app.get("/tags")
    async def by_url(filters: Annotated[TagFilters, Query()]) -> Page[TagPublic]:
        return await filters.page(Tag.find().select(TagPublic))

    app.include_router(router)
    async with db:
        for key in "ab":
            await Tag.insert(Tag(id=key, label=key))
    async with client(app) as http:
        for path in ("/tags", "/v1/tags"):
            found = await http.request("QUERY", path, json={"where": {"label": "b"}})
            assert [t["id"] for t in found.json()["items"]] == ["b"]
            assert found.headers["accept-query"] == "application/json"

            async def status(content: str, kind: str | None, path: str = path) -> int:
                headers = {} if kind is None else {"content-type": kind}
                answer = await http.request("QUERY", path, content=content, headers=headers)
                if answer.status_code in (400, 415):
                    assert answer.headers["accept-query"] == "application/json"
                return answer.status_code

            assert await status("{}", "application/problem+json; charset=utf-8") == 200
            assert await status("{}", None) == 400
            assert await status("label=b", "application/x-www-form-urlencoded") == 415
            assert await status("{", "application/json") == 422
            assert await status('{"where": {"id": "a"}}', "application/json") == 422
        assert (await http.get("/tags")).status_code == 200

        paths = (await http.get("/openapi.json")).json()["paths"]
        for path in ("/tags", "/v1/tags"):
            assert paths[path]["query"]["requestBody"] == {
                "required": True,
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/TagFilters"}}
                },
            }
        assert paths["/v1/tags"]["query"]["tags"] == ["v1"]


async def test_errors(db: OdeemContext) -> None:
    app = FastAPI(dependencies=[activate(db)])
    add_error_handlers(app)

    @app.get("/tags/{key}")
    async def one(key: str) -> TagPublic:
        return await Tag.find().where(Tag.id.eq(key)).select(TagPublic).one()

    @app.get("/tags")
    async def tags(filters: Annotated[TagFilters, Query()]) -> Page[TagPublic]:
        return await filters.page(Tag.find().select(TagPublic))

    @app.get("/conflict")
    async def conflict() -> None:
        raise RevisionConflictError("Secret.path")

    @app.get("/bug")
    async def bug() -> None:
        raise NoActiveContextError("bug")

    async with db:
        for key in "ab":
            await Tag.insert(Tag(id=key, label="x"))
    async with client(app) as http:
        missing = await http.get("/tags/z")
        assert (missing.status_code, missing.json()) == (404, {"detail": "Not Found"})
        cursor = (await http.get("/tags?size=1")).json()["next"]
        for params in ("after=nope", f"after={cursor}&sort=-id"):
            answer = await http.get(f"/tags?{params}")
            assert answer.status_code == 422
            assert answer.json()["detail"][0]["type"] == "invalid_cursor"
        stale = await http.get("/conflict")
        assert stale.status_code == 409 and "Secret" not in stale.text
        with pytest.raises(NoActiveContextError):
            await http.get("/bug")
    assert _active.get() is None


async def test_a_dependency_must_return_a_context() -> None:
    app = FastAPI(dependencies=[activate(lambda: None)])  # type: ignore[arg-type,return-value]

    @app.get("/")
    async def root() -> None: ...

    async with client(app) as http:
        with pytest.raises(TypeError, match="must return an OdeemContext"):
            await http.get("/")
