# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/). During 0.x any release can break the API; breaking
changes are listed here with how to migrate.

## 0.1.0a1 — Unreleased

First experimental release.

- Models with typed field references (`Attr`) and public metadata, usable without a connection.
- Contracts for creation, partial updates and output, declared or dynamic.
- `OdeemContext`, resolved at execution time and isolated per task, and `transaction()`.
- `find`, `insert`, `update`, `delete`, `one_and_return`, `count`, `explain` and `stream`.
