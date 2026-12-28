# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/). During 0.x any
release can break the API; breaking changes are listed here with how to migrate.

## 0.1.0a1 — 2026-12-28

### New and changed

- New package for web frameworks, one extra each. `odeem-adapters[fastapi]` has `activate()`, which opens a context per request, `query()`, for routes of the HTTP `QUERY` method, and `add_error_handlers()`, which answers 404, 409 and 422. It needs FastAPI 0.118 or later. ([#17](https://github.com/UrielCuriel/odeem/pull/17))
