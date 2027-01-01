# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/). During 0.x any
release can break the API; breaking changes are listed here with how to migrate.

## 0.1.0a1 — 2027-01-01

### New and changed

- First version: tasks stored in the same transaction as your data, and a worker with retries, renewal of what it runs and `run.finish()`, which stores a result and ends its task together. It is experimental. ([#81](https://github.com/UrielCuriel/odeem/pull/81))
- `worker.schedule()` enqueues a task periodically, once among all the workers, with `every()`, `daily()`, `monthly()` or a function of your own. After a stop it enqueues the latest missed one. ([#90](https://github.com/UrielCuriel/odeem/pull/90))
