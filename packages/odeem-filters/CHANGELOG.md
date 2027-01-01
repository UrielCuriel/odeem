# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/). During 0.x any
release can break the API; breaking changes are listed here with how to migrate.

## 0.1.0a2 — 2027-01-01

### New and changed

- `filter_by()` accepts a field inside a discriminated union. ([#30](https://github.com/UrielCuriel/odeem/pull/30))

## 0.1.0a1 — 2026-12-28

### New and changed

- New package: `Filters` and `PagedFilters` declare, with `filter_by()` and `sort_by()`, the JSON document that an external client may filter, sort and page with. It suits the HTTP `QUERY` method, and works with `POST` and `GET`. ([#16](https://github.com/UrielCuriel/odeem/pull/16))
