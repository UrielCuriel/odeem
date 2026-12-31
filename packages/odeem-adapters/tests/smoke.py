"""Checks an installed package, without development dependencies or MongoDB.

uv run --isolated --no-project --with "$(echo dist/*.whl)[fastapi]" \\
    packages/odeem-adapters/tests/smoke.py 0.1.0a1
"""

import asyncio
import sys
from importlib.metadata import metadata
from importlib.resources import files
from importlib.util import find_spec
from typing import Any

from odeem import OdeemContext
from odeem.context import current_scope
from odeem.errors import NotFoundError
from pymongo import AsyncMongoClient

info = metadata("odeem-adapters")
assert info["Version"] == sys.argv[1], info["Version"]
assert info["License-Expression"] == "Apache-2.0" and info["License-File"] == "LICENSE"
assert "site-packages" in str(files("odeem_adapters")), "the source code was imported"
assert files("odeem_adapters").joinpath("py.typed").is_file()
assert files("odeem_adapters").joinpath("fastapi.py").is_file()
assert info.get_all("Provides-Extra") == ["fastapi"]


async def main() -> None:
    from fastapi import FastAPI
    from odeem_adapters.fastapi import activate, add_error_handlers

    client: AsyncMongoClient[Any] = AsyncMongoClient(connect=False)
    app = FastAPI(dependencies=[activate(OdeemContext(client["smoke"]))])
    add_error_handlers(app)

    @app.get("/")
    async def root() -> None:
        assert current_scope().context.database.name == "smoke"
        raise NotFoundError

    sent: list[Any] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Any) -> None:
        sent.append(message)

    request = {"type": "http", "method": "GET", "path": "/", "query_string": b"", "headers": []}
    await app(request, receive, send)
    assert sent[0]["status"] == 404, sent
    await client.close()


if find_spec("fastapi"):
    asyncio.run(main())
else:
    print("without the fastapi extra: only the package is checked")
    assert not {"fastapi", "starlette"} & {*sys.modules}
print("ok", info["Version"])
