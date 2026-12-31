---
title: Declared indexes and inspection
description: "Indexes declared in the model, and a read-only comparison with MongoDB"
author: Claude, for Uriel
created: 2026-12-25
updated: 2026-12-29
status: Implemented
tags:
  - indexes
---

# Declared indexes and inspection

- Approved by Uriel (2026-12-28)
- Date: 2026-12-25
- Evidence: `packages/odeem/tests/test_indexes.py`, against MongoDB 6 and 8 (A10 and A27)

## Decision

```python
class Note(Model, collection="notes"):
    ...

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        return (
            Index(cls.author.asc(), cls.created_at.desc()),
            Index(cls.title.asc(), name="open_title", unique=True, where=cls.open.eq(True)),
        )

async with db:
    plan = await Note.inspect_indexes()
```

- Indexes are declared with typed references, in a method because the fields do not exist yet inside the class body.
  `UniqueIndex()` still works for the case of a single field, also in an embedded model.
- `declared_indexes(Note)` validates without a connection: repeated names, keys of another model, a TTL on something that
  is not a date, and partial filters that MongoDB does not accept. Two indexes with the same keys and different filters
  are valid, but need different names.
- `inspect_indexes()` only reads. It classifies each index:

| Status | Meaning |
| --- | --- |
| `missing` | It does not exist and can be created |
| `equivalent` | It exists with the same definition, even under another name |
| `different` | It exists with other options; MongoDB would refuse to create the declared one |
| `conflict` | Another index, with other keys, has the name |
| `additional` | It exists and is not declared; it may belong to another application |

- What cannot be compared appears in `unverified` instead of being taken as good.
- `satisfied` is about presence: every declared index is listed with an equivalent definition. It ignores `unverified`,
  and it is also true while an index is being built, even if the build then fails because of duplicates. A guarantee
  that needs a unique index must check that its build has finished.

## Creating indexes

Odeem does not create them. Whoever wants to passes what is missing to the driver, after reviewing it:

```python
await db.database["notes"].create_indexes([c.declared.to_pymongo() for c in plan.missing if c.declared])
```

A way to apply them is left for later, with confirmation for anything destructive.

## Consequences

- `indexes` and `inspect_indexes` become reserved names in a `Model`.
- There are only ascending and descending keys. Text, geospatial and hashed indexes come out as `additional`.
- `UniqueIndex()` on a field that may be missing or `null` accepts a single document without a value, as in MongoDB.
  Allowing several needs a partial index.
