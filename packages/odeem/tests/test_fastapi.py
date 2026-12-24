"""R2: los contratos declarados funcionan como modelos normales de FastAPI."""

from datetime import UTC, datetime

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from models import Author, Note, NoteCreate, NotePatch, NoteSummary
from odeem import materialize

app = FastAPI()


@app.post("/notes", response_model=NoteSummary)
async def create(data: NoteCreate) -> Note:
    note = materialize(Note, data, now=datetime.now(UTC))
    note.author = Author(name="Ada", email="ada@example.org")
    return note


@app.patch("/notes")
async def patch(data: NotePatch) -> list[str]:
    return sorted(data.provided())


async def test_request_response_and_openapi() -> None:
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:
        created = await http.post("/notes", json={"title": "a", "body": "b"})
        assert created.status_code == 200
        assert created.json().keys() == {"id", "title", "author", "created_at"}
        assert created.json()["author"] == {"name": "Ada"}
        assert (await http.post("/notes", json={"title": "a" * 41, "body": ""})).status_code == 422
        assert (
            await http.post("/notes", json={"title": "a", "body": "", "id": "x"})
        ).status_code == 422
        assert (await http.patch("/notes", json={"subtitle": None})).json() == ["subtitle"]
        assert (await http.patch("/notes", json={})).json() == []
        assert (await http.patch("/notes", json={"title": None})).status_code == 422

        schemas = (await http.get("/openapi.json")).json()["components"]["schemas"]
        assert schemas["NoteCreate"]["properties"]["title"]["maxLength"] == 40
        assert "required" not in schemas["NotePatch"]
        assert "email" not in str(schemas) and "internal_tag" not in str(schemas)
