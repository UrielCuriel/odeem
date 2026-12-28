# FastAPI

[Contracts](contracts.md) are Pydantic models, so FastAPI uses them as they are for the request body, the response and
the OpenAPI schema. Two separate packages add the rest. This page uses both, and neither needs the other:

```bash
pip install --pre "odeem-adapters[fastapi]"   # a context per request, QUERY routes and error responses
pip install --pre odeem-filters               # what a client may filter and sort by
```

```python
from datetime import datetime
from typing import Annotated

from fastapi import FastAPI, Query
from pydantic import Field
from pymongo import AsyncMongoClient

from odeem import (
    Attr,
    Contract,
    CreatedAt,
    Generated,
    Id,
    Internal,
    Model,
    OdeemContext,
    Page,
    default,
    omitted,
)
from odeem_adapters.fastapi import activate, add_error_handlers, query
from odeem_filters import PagedFilters, filter_by, sort_by


class Note(Model, collection="notes"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[Annotated[str, Field(max_length=80)]]
    open: Attr[bool] = default(True)
    owner: Attr[Annotated[str, Internal()]]
    created_at: Attr[Annotated[datetime, CreatedAt()]]


class NoteCreate(Contract[Note]):
    title: str


class NotePatch(Contract[Note]):
    title: str = omitted()
    open: bool = omitted()


class NotePublic(Contract[Note]):
    id: Id
    title: str
    open: bool
    created_at: datetime


client = AsyncMongoClient("mongodb://localhost:27017")
db = OdeemContext(client["guide"])

app = FastAPI(dependencies=[activate(db)])
app.openapi_version = "3.2.0"  # The first one that describes QUERY.
add_error_handlers(app)
```

`activate(db)` activates the context before the route runs, and keeps it until the response has been sent, streaming
included.

## Create, read and change

```python
OWNER = "ada"  # In a real application, the authenticated user.


@app.post("/notes", status_code=201)
async def create(data: NoteCreate) -> NotePublic:
    note = await Note.insert(data, owner=OWNER)
    return NotePublic.model_validate(note)


@app.get("/notes/{note_id}")
async def read(note_id: Id) -> NotePublic:
    mine = Note.find().where(Note.id.eq(note_id), Note.owner.eq(OWNER))
    return await mine.select(NotePublic).one()


@app.patch("/notes/{note_id}", status_code=204)
async def change(note_id: Id, patch: NotePatch) -> None:
    if patch.provided():
        mine = Note.update().where(Note.id.eq(note_id), Note.owner.eq(OWNER))
        await mine.apply(patch).one()
```

A contract limits the shape of the data, not who can see it. Checking the owner is up to you.

## Lists with filters

Declare what a client may filter and sort by, and receive it with the HTTP `QUERY` method. It reads, like `GET`, and has
a body, like `POST`:

```python
class NoteFilters(PagedFilters[Note]):
    open = filter_by(Note.open.eq)
    title = filter_by(Note.title.eq, Note.title.in_, max_values=20)
    created_at = filter_by(Note.created_at.gte, Note.created_at.lt)
    sort = sort_by(Note.created_at.desc(), Note.title.asc())


@query(app, "/notes")
async def search(filters: NoteFilters) -> Page[NotePublic]:
    mine = Note.find().where(Note.owner.eq(OWNER)).select(NotePublic)
    return await filters.page(mine)
```

```bash
curl -X QUERY http://localhost:8000/notes -H 'Content-Type: application/json' \
  -d '{"where": {"open": true}, "sort": ["title"], "size": 10}'
```

The answer has `items` and `next`. Send `next` back as `after` to get the following page. The conditions are added to
those of your query, so a client cannot reach the notes of another owner. [Filters](filters.md) describes the document.

`query()` takes the options of `@app.post()`, and works on an `APIRouter` too. A body that is not JSON is refused with
415. From a browser on another origin, allow the method: `CORSMiddleware(allow_methods=["QUERY"], ...)`.

### Clients that cannot send QUERY

Some proxies and older tools only know `GET` and `POST`. The same class works for both:

```python
@app.post("/notes/search")
async def search_by_post(filters: NoteFilters) -> Page[NotePublic]:
    return await search(filters)


@app.get("/notes")
async def search_by_url(filters: Annotated[NoteFilters, Query()]) -> Page[NotePublic]:
    return await search(filters)
```

In a URL, `where` is the same JSON as text: `GET /notes?where={"open":true}&sort=title`, with `where` percent-encoded.
Since version 0.160, FastAPI rejects any parameter that is not in the class, even if the route declares it. Add yours to
the class.

## Try it

```python
from httpx import ASGITransport, AsyncClient

async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:
    created = (await http.post("/notes", json={"title": "Hello"})).json()
    print(sorted(created))  # ['created_at', 'id', 'open', 'title']

    url = f"/notes/{created['id']}"
    print((await http.patch(url, json={"open": False})).status_code)  # 204
    print((await http.get(url)).json()["open"])  # False

    found = await http.request("QUERY", "/notes", json={"where": {"open": False}})
    print(len(found.json()["items"]))  # 1
    secret = await http.request("QUERY", "/notes", json={"where": {"owner": "bob"}})
    print(secret.status_code)  # 422
    print(len((await http.get("/notes", params={"where": '{"open": false}'})).json()["items"]))  # 1
    print((await http.get(f"/notes/{'0' * 24}")).status_code)  # 404
```

## Errors

| Error | Response |
| --- | --- |
| `NotFoundError`, from `one()` | 404 |
| `RevisionConflictError` and other outdated writes | 409 |
| `InvalidCursorError` | 422 |

The responses do not name models or fields. Any other Odeem error is a 500, because it is a bug in the program. PyMongo
errors are not handled either: a repeated value in a unique index raises `DuplicateKeyError`, and what to answer
depends on your application.

## A database per tenant

`activate()` also takes a dependency that returns the context:

```python
from fastapi import Header, HTTPException

TENANTS = {"acme": db}


async def tenant(x_tenant: Annotated[str, Header()]) -> OdeemContext:
    if x_tenant not in TENANTS:
        raise HTTPException(403)
    return TENANTS[x_tenant]


tenant_app = FastAPI(dependencies=[activate(tenant)])
```

## Background work

`BackgroundTasks` run inside the context of the request. A task created with `asyncio.create_task()` may outlive it, and
must activate its own with `async with db:`.
