# odeem-adapters

Uses [Odeem](https://github.com/UrielCuriel/odeem/tree/main/packages/odeem) in web frameworks. Each one is a module with
its own extra, so you only install yours. It is an alpha, like Odeem itself.

| Framework | Install | Import |
| --- | --- | --- |
| FastAPI 0.118 or later | `pip install --pre "odeem-adapters[fastapi]"` | `odeem_adapters.fastapi` |

## FastAPI

```python
from fastapi import FastAPI

from odeem import OdeemContext
from odeem_adapters.fastapi import activate, add_error_handlers, query

db = OdeemContext(client["example"])
app = FastAPI(dependencies=[activate(db)])
add_error_handlers(app)


@query(app, "/notes")
async def search(filters: NoteFilters) -> Page[NotePublic]: ...
```

- `activate(db)` activates the context for each request, until its response has been sent. To choose the database per
  request, pass a dependency that returns an `OdeemContext`.
- `query(app, path)` adds a route for the HTTP `QUERY` method, with its body in OpenAPI.
- `add_error_handlers(app)` answers 404 when `one()` finds nothing, 409 to an outdated `save()`, and 422 to an invalid
  page cursor.

Contracts and `Page` work in FastAPI without this package. To let a client filter and sort, see
[odeem-filters](https://github.com/UrielCuriel/odeem/tree/main/packages/odeem-filters).
