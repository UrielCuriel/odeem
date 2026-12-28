"""FastAPI: a context per request, `QUERY` routes, and responses to the errors of Odeem.

Install it with `odeem-adapters[fastapi]`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.openapi.constants import METHODS_WITH_BODY
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from odeem import OdeemContext
from odeem.errors import InvalidCursorError, NotFoundError, StaleDocumentError

__all__ = ["activate", "add_error_handlers", "query"]

_ACCEPT_QUERY = {"Accept-Query": "application/json"}


def activate(
    context: OdeemContext | Callable[..., OdeemContext] | Callable[..., Awaitable[OdeemContext]],
) -> Any:
    """Dependency that activates a context for each request, until its response has been sent.

    Use it as `FastAPI(dependencies=[activate(db)])`, or in a router or a route. Instead of a
    context it takes a dependency that returns one, for example to choose it by tenant.
    """
    if isinstance(context, OdeemContext):
        fixed = context

        async def scope() -> AsyncIterator[OdeemContext]:
            async with fixed.scope():
                yield fixed

        return Depends(scope)

    chosen = Depends(context)

    async def chosen_scope(db: Any = chosen) -> AsyncIterator[OdeemContext]:
        if not isinstance(db, OdeemContext):
            raise TypeError("The dependency passed to activate() must return an OdeemContext")
        async with db.scope():
            yield db

    return Depends(chosen_scope)


def query[F: Callable[..., Any]](
    router: FastAPI | APIRouter, path: str, **options: Any
) -> Callable[[F], F]:
    """Route for the HTTP `QUERY` method, which reads like `GET` and has a body like `POST`.

    `@query(app, "/notes")` takes the options of `@app.post()`. It follows RFC 10008: a body that
    is not JSON is refused with 400 or 415, and responses announce `Accept-Query`. The body
    appears in OpenAPI, which has this method since version 3.2.
    """
    # FastAPI leaves the body of QUERY out of OpenAPI. Once it does not, this changes nothing.
    METHODS_WITH_BODY.add("QUERY")
    target = router.router if isinstance(router, FastAPI) else router

    def register(endpoint: F) -> F:
        target.add_api_route(
            path, endpoint, methods=["QUERY"], route_class_override=_QueryRoute, **options
        )
        return endpoint

    return register


class _QueryRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def checked(request: Request) -> Response:
            media = request.headers.get("content-type", "").partition(";")[0].strip().lower()
            if not media:
                raise HTTPException(400, "Content-Type is missing", _ACCEPT_QUERY)
            kind, _, subtype = media.partition("/")
            if kind != "application" or not (subtype == "json" or subtype.endswith("+json")):
                raise HTTPException(415, "The body must be JSON", _ACCEPT_QUERY)
            response = await handle(request)
            response.headers.setdefault("Accept-Query", _ACCEPT_QUERY["Accept-Query"])
            return response

        return checked


def add_error_handlers(app: FastAPI) -> None:
    """Answer 404, 409 and 422 to errors that depend on the request or on concurrent writes.

    `NotFoundError` is 404, `StaleDocumentError` is 409 and `InvalidCursorError` is 422. The
    responses do not name models or fields. Any other Odeem error is still a server error.
    """
    app.add_exception_handler(NotFoundError, _not_found)
    app.add_exception_handler(StaleDocumentError, _conflict)
    app.add_exception_handler(InvalidCursorError, _invalid_cursor)


async def _not_found(request: Request, error: Exception) -> JSONResponse:
    return JSONResponse({"detail": "Not Found"}, 404)


async def _conflict(request: Request, error: Exception) -> JSONResponse:
    return JSONResponse({"detail": "The document changed since it was read"}, 409)


async def _invalid_cursor(request: Request, error: Exception) -> JSONResponse:
    # The shape that FastAPI documents in OpenAPI for a 422.
    detail = {"type": "invalid_cursor", "loc": ["query"], "msg": "The page cursor is not valid"}
    return JSONResponse({"detail": [detail]}, 422)
