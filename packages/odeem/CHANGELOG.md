# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/). During 0.x any release can break the API; breaking
changes are listed here with how to migrate.

## 0.1.0a2 — 2026-12-28

### Fixed

- `select()` no longer fails when a field read through a nested contract is null. ([#15](https://github.com/UrielCuriel/odeem/pull/15))

## 0.1.0a1 — 2026-12-28

First experimental release.

- Models with typed field references (`Attr`) and public metadata, usable without a connection.
- Contracts for creation, partial updates and output, declared or dynamic.
- `OdeemContext`, resolved at execution time and isolated per task, and `transaction()`.
- `find`, `insert`, `update`, `delete`, `one_and_return`, `count`, `explain` and `stream`.

### Breaking changes

- A `Model` can no longer have fields named `save` or `replace`. Rename the field and keep its
  stored name with `BsonName`. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- A `Model` can no longer have fields named `indexes` or `inspect_indexes`. Rename the field and
  keep its stored name with `BsonName`. ([#6](https://github.com/UrielCuriel/odeem/pull/6))

### New and changed

- `entity.save()` sends only the fields that changed since the entity was read. It never recreates a deleted
  document. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- `Revision()` marks a managed counter for optimistic concurrency: an outdated `save()` or `replace()` raises
  `RevisionConflictError`. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- `entity.replace()` overwrites the whole document, and refuses to erase fields the model does not declare
  unless you pass `drop_unknown=True`. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- `save_command()` shows what `save()` would send, without a connection. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- Sets are stored in a stable order. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- `Model.indexes()` declares compound, partial, unique, sparse and expiring indexes with typed fields.
  `inspect_indexes()` compares them with the ones in MongoDB and never changes anything. ([#6](https://github.com/UrielCuriel/odeem/pull/6))
- `Ref[User]` stores the identity of another document, checked statically against the model. Nothing is loaded
  until you call `load_refs()`, which uses a single query. ([#8](https://github.com/UrielCuriel/odeem/pull/8))
- `query.page(size, after)` returns a page and the cursor of the next one. The identity breaks ties, so documents
  that do not change are neither repeated nor skipped. ([#10](https://github.com/UrielCuriel/odeem/pull/10))

### Fixed

- Reading and writing documents takes less CPU, above all with many embedded models: field types are inspected once per model instead of once per value. ([#11](https://github.com/UrielCuriel/odeem/pull/11))
