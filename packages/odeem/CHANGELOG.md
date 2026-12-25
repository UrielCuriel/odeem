# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/). During 0.x any release can break the API; breaking
changes are listed here with how to migrate.

## Unreleased

- `entity.save()` sends only the fields that changed since the entity was read. It never recreates a deleted
  document.
- `Revision()` marks a managed counter for optimistic concurrency: an outdated `save()` or `replace()` raises
  `RevisionConflictError`.
- `entity.replace()` overwrites the whole document, and refuses to erase fields the model does not declare
  unless you pass `drop_unknown=True`.
- `save_command()` shows what `save()` would send, without a connection.
- `Model.indexes()` declares compound, partial, unique, sparse and expiring indexes with typed fields.
  `inspect_indexes()` compares them with the ones in MongoDB and never changes anything.
- Sets are stored in a stable order.
- **Breaking:** a `Model` can no longer have fields named `save`, `replace`, `indexes` or
  `inspect_indexes`. Rename the field and keep its
  stored name with `BsonName`.

## 0.1.0a1 — Unreleased

First experimental release.

- Models with typed field references (`Attr`) and public metadata, usable without a connection.
- Contracts for creation, partial updates and output, declared or dynamic.
- `OdeemContext`, resolved at execution time and isolated per task, and `transaction()`.
- `find`, `insert`, `update`, `delete`, `one_and_return`, `count`, `explain` and `stream`.
