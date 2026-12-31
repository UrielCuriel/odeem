# ADR-0007: License, distribution and compatibility

- Status: accepted
- Date: 2026-12-24

## Decision

- Apache-2.0 license, as DESIGN.md §3 foresees.
- Three distributions with their own version, because not everyone needs everything: `odeem`, `odeem-filters` and
  `odeem-adapters`, with one extra per framework. The first release of each is `0.1.0a1`.
- Everything in the repository is in English. The design documents were in Spanish until 2026-12-29, when Uriel changed
  this point.
- The declared minimums are versions that pass the suite:

| Component | Supported | Checked |
| --- | --- | --- |
| Python | 3.14 or later | 3.14.6 |
| Pydantic | 2.12.5 up to, not including, 3 | 2.12.5, 2.13.0, 2.13.5 and 2.14.4 |
| PyMongo | 4.15.2 up to, not including, 5 | 4.15.2 and 4.20.3 |
| MongoDB | 6, 7 and 8 | 6.0.28, 7.0.50 and 8.3.18 |

Pydantic 2.12.0 fails when it defines a model whose `@model_validator` is annotated with the class itself. PyMongo 4.15.2
is the first version with binaries for Python 3.14.

## Consequences

- CI runs the minimums with MongoDB 6, and the lockfile versions with MongoDB 7 and 8. Not every combination is tested,
  nor are sharded clusters.
- Publishing happens from GitHub Actions, with no stored tokens and with manual approval ([RELEASING.md](../RELEASING.md)).
- The version and the changelog come from the pull request labels; they are not edited by hand.
- During 0.x any version may break the API; the changelog explains how to migrate.
