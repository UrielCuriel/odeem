# ADR-0009: Go after P0

- Status: accepted by Uriel (2026-12-24)
- Evidence: [P0-RESULTS.md](../research/P0-RESULTS.md) and [R0-COMPARISON.md](../research/R0-COMPARISON.md)

## Decision

Odeem is built as an independent ODM, limited to P1 and P2 until the first release. This is R4 in
[RESEARCH.md](../RESEARCH.md).

## Reason

All four gates pass. No library tested brings together contracts derived from the model, a typed field selector and a
context that is resolved when the operation runs and fails if there is none.

## Alternatives

- **A small layer** (about 64 lines over PyMongo and Pydantic): far less maintenance, but without static typing, filter
  validation, conflict detection or scope validity.
- **Not building it:** rejected for the same reason.

## Consequences

The code in `packages/odeem` goes from prototype to the base of the core. Diff, `save()`, revision, indexes, references
and integrations stay out until P3 or later.
