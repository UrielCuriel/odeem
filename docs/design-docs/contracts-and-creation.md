---
title: Contracts and creation
description: "Classes derived from a model to receive, return and create data"
author: Claude, for Uriel
created: 2026-12-24
updated: 2026-12-29
status: Implemented
tags:
  - contracts
---

# Contracts and creation

- Approved by Uriel (2026-12-24)
- Date: 2026-12-24
- Evidence: [P0-RESULTS.md](../research/P0-RESULTS.md), R2

## Decision

A contract is a class that repeats name and type, and inherits the rest:

```python
class NoteCreate(Contract[Note]):
    title: str

class NotePatch(Contract[Note]):
    title: str = omitted()
```

- When the class is defined, it is checked that each field exists, that type and nullability match, and that no internal
  field is exposed, not even inside embedded documents. `internal=True` opens the internal ones on purpose.
- Constraints and validators written in `Annotated` are inherited. A `@field_validator` of the model cannot be carried
  over safely, so the contract is rejected instead of losing it.
- `omitted()` makes a field optional without making it nullable.
- `Note.insert(contract, password_hash=...)` fills in the id and dates, validates the whole entity and returns it. A
  contract cannot provide managed values.

## Consequences

- Contracts are Pydantic models, and FastAPI uses them without an adapter.
- Name and type are written twice; static analysis requires it.
- Dynamic contracts (`Note.contract(...)`) are only validated at runtime.
- A model with `@model_validator` does not accept partial updates except with `without_model_validators()`, because the
  invariant cannot be checked without reading the entity.
- A contract's alias (`Field(alias=...)`) belongs to the boundary, for example HTTP; the name in MongoDB is declared in
  the model with `BsonName`.
