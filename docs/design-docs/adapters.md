---
title: Framework adapters
description: "odeem-adapters, one module and one extra per framework"
author: Claude, for Uriel
created: 2026-12-28
updated: 2026-12-29
status: Implemented
tags:
  - integrations
---

# Framework adapters

- Approved by Uriel (2026-12-28)
- Date: 2026-12-28
- Evidence: `packages/odeem-adapters/tests/test_fastapi_adapter.py`, against MongoDB 8 and FastAPI 0.118, 0.140 and 0.168

## Decision

**Adapters live in `odeem-adapters`.** Each framework is a module and an extra: `odeem-adapters[fastapi]` installs FastAPI,
and `odeem_adapters.fastapi` is what gets imported. Another framework is added the same way, without creating or
publishing another package.

- Installing the package without extras installs no framework, and importing one module does not import the others.
- It does not depend on `odeem-filters` either. The core imports neither of them, and a test checks it.
- `odeem[fastapi]` is not used, because the core's version would be tied to that of the adapters, which depend on it.
- For now there is only an adapter for FastAPI. Each new one needs its own tests, and will be made when someone uses it.

**The FastAPI one has three functions:**

```python
app = FastAPI(dependencies=[activate(db)])
add_error_handlers(app)

@query(app, "/notes")
async def search(filters: NoteFilters) -> Page[NotePublic]: ...
```

- `activate()` opens a scope per request and closes it when the response has finished, also when streaming. Instead of a
  context it accepts a dependency that returns one, for example to choose each customer's database.
- `query()` declares a route for the HTTP method `QUERY`. FastAPI already receives it with
  `api_route(methods=["QUERY"])`, but it has no `@app.query()` and leaves the body out of OpenAPI. It also follows
  RFC 10008: it answers 400 if `Content-Type` is missing, 415 if it is not JSON, and announces `Accept-Query`.
- `add_error_handlers()` answers 404 to `NotFoundError`, 409 to `StaleDocumentError` and 422 to `InvalidCursorError`,
  without naming models or fields. It is a separate call because not every application wants that 404. Any other Odeem
  error is still a 500: it is a fault in the program, not in the request.
- Contracts, filters and `Page[Contract]` already work in FastAPI without an adapter. No routes are generated, and
  authorization still belongs to the application.

## Consequences

- `query()` adds `"QUERY"` to `fastapi.openapi.constants.METHODS_WITH_BODY`, which affects the whole process: it also
  documents the body of other `QUERY` routes. This is preferred to writing the schema separately, because FastAPI then
  resolves repeated names. When FastAPI supports it, that line can go.
- OpenAPI has the `query` operation since version 3.2, and FastAPI declares 3.1. The application must set
  `app.openapi_version = "3.2.0"`.
- FastAPI 0.118 or later is needed: before that, dependencies with `yield` were closed before the response was sent, and
  streaming would fail with `ExpiredContextError`.
- `BackgroundTasks` run inside the scope of their request. A task created with `asyncio.create_task` that outlives the
  request must activate its own; otherwise it fails with `ExpiredContextError`.

## Performance

CPU per request, without a network, in microseconds (minimum of 9 series of 500):

| Empty route with this dependency | µs |
| --- | --- |
| None | 32.6 |
| One with `yield` that does nothing | 62.2 |
| `activate(db)` | 65.9 |
| `activate(dependency)` | 73.2 |

Almost all of it is what FastAPI charges for any dependency with `yield`; the scope adds about 4 µs.

| `QUERY` route with a two-condition filter | µs |
| --- | --- |
| `api_route(methods=["QUERY"])` | 58.2 |
| `query()` | 60.2 |
