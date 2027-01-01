# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/). During 0.x any
release can break the API; breaking changes are listed here with how to migrate.

## 0.1.0a1 — 2027-01-01

### New and changed

- New package: data migrations as files that are applied, continued and reverted on their own. The `odeem-migrations` command finds the documents that the models cannot read, drafts a migration from what changed in them, runs it, and creates the declared indexes that are missing. ([#29](https://github.com/UrielCuriel/odeem/pull/29))
- Seeds, apart from migrations: `odeem-migrations seed` adds the documents that must exist, everywhere or only in some environments, and can be repeated. ([#29](https://github.com/UrielCuriel/odeem/pull/29))
- Each database records its environment with `odeem-migrations environment`, and seeds say where they run, with `["*"]` for everywhere. ([#78](https://github.com/UrielCuriel/odeem/pull/78))
- A seed can list the fields that it updates, and run only once. ([#78](https://github.com/UrielCuriel/odeem/pull/78))
- `Run` needs confirmation unless it says `destructive=False`. `Update` and `Transform` accept `destructive=True`. ([#78](https://github.com/UrielCuriel/odeem/pull/78))

### Fixed

- Reverting a migration fails if an applied one requires it, even when the file of that one no longer exists. ([#60](https://github.com/UrielCuriel/odeem/pull/60))
- The command warns when documents are pending again after a migration, and never prints stored values. ([#60](https://github.com/UrielCuriel/odeem/pull/60))
