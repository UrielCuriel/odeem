---
title: Bulk writes
description: "insert_many() and save_many(): many writes in one request"
author: Claude, for Uriel
created: 2026-12-28
updated: 2026-12-29
status: Implemented
tags:
  - writes
---

# Bulk writes

- Approved by Uriel (2026-12-29)
- Evidence: `packages/odeem/tests/test_bulk.py`, against MongoDB 6, 7 and 8

## Decision

```python
notes = await Note.insert_many([NoteCreate(title="a"), NoteCreate(title="b")])
for note in notes:
    note.title += "!"
await Note.save_many(notes)   # how many had changes
```

**`insert_many()`** does with many documents what `insert()` does with one.

- It accepts contracts or entities and returns the stored entities, in the same order and ready for `save()`.
- Managed fields are filled in the same way. All the documents of a call share the same date.
- Internal values passed by name apply to every contract.
- It validates every document before sending any.

**`save_many()`** does with many entities what `save()` does with one ([saving](saving-and-revision.md)): it sends only
what changed, checks the revision and never upserts.

- It validates every entity before sending any.
- It rejects two entities with changes and the same identity: one would overwrite the other.
- On MongoDB 8 it uses the `bulkWrite` command, which says which writes found their document. Earlier versions only give
  the total, so it would not be known whose a conflict is. With them, one write per entity is sent: the result is the
  same, without the gain in speed.

**Partial rejections.** A unique index can reject some documents and accept others, and a revision may not match. All of
them are tried and, if any fails, `PartialWriteError` is raised:

- `written` has the entities that were stored.
- `failed` has the error of each of the others, by position. It is the same one `insert()` or `save()` would give, but
  without the document, which PyMongo includes.

Inside `transaction()` there are two cases:

- **MongoDB rejects a document**, for example because of a unique index: it aborts the whole transaction, so `written` is
  empty.
- **An entity did not match**, because it was deleted or its revision changed: for MongoDB that is not an error, and the
  transaction is still open. `written` has the others. They are stored only if the block goes on to commit. If the error
  leaves the block, as is usual, everything is undone, also in memory. `save()` behaves the same.

**What is known after a failure.** `written` never claims more than what the server answered:

| What happens | What is raised | What is known |
| --- | --- | --- |
| Something is invalid | The validation error | Nothing was sent |
| Some documents are rejected | `PartialWriteError` | Each one is in `written` or in `failed` |
| Some are rejected and the write concern is not met | `PartialWriteError`, with the `WriteConcernError` as its cause | The same, but what was written could be lost if the primary fails |
| Only the write concern is not met | The driver's error | Everything was written, but could be lost in the same way |
| The connection drops or the time runs out | The driver's error | Any part may have been stored |

In the last two the entities in memory keep their previous state. `save_many()` can be repeated: with `Revision()`, what
was already stored gives a conflict instead of being applied twice. `insert_many()` can be repeated if the identities are
set before the call: what was already stored gives a duplicate key.

If two documents of one `insert_many()` clash with each other, one is stored and the other is in `failed`. MongoDB does not
promise that it is the first, because the documents are not sent as an ordered list.

Before MongoDB 8, `save_many()` sends one write per entity and stops at the first one that fails to meet the write
concern, with the driver's error. The later ones are not sent.

## Alternatives

- **Stopping at the first error (`ordered=True`), as PyMongo does:** it says nothing about the documents that follow, and
  forces repeating the call once per failure.
- **Letting PyMongo's `BulkWriteError` through:** its text includes the complete documents, and it does not give the
  stored entities.
- **Returning a result with the errors inside:** whoever does not look at it loses documents without finding out.
- **On MongoDB 7 and earlier, grouping and finding out afterwards what failed:** if another process writes in between, an
  applied write cannot be told from a conflict, and repeating it could apply it twice.

## Consequences

- `insert_many` and `save_many` become reserved names in a `Model`.
- All the entities are in memory at once. There is no splitting into batches: the caller decides it.
- There is no upsert. It needs to define how the creation and the change combine, so it will have its own design.

## Performance

Medians per call, alternating the variants, with the server on the same machine. In parentheses, how many times the cost
of PyMongo with a hand-written Pydantic model, which does not return entities.

| Insert | | PyMongo + Pydantic | Odeem | Beanie 2.4.0 |
| --- | --- | --- | --- | --- |
| 1000 small | CPU, ms | 12.1 | 32.5 (2.7) | 45.7 (3.8) |
| | Total, ms | 19.8 | 39.1 | 53.0 |
| 10 small | CPU, ms | 0.73 | 1.03 (1.4) | 1.23 (1.7) |
| | Total, ms | 1.71 | 2.06 | 2.33 |
| 100 with 50 embedded | CPU, ms | 8.2 | 30.2 (3.7) | 35.8 (4.4) |
| | Total, ms | 12.6 | 33.6 | 39.9 |

Inserting those 1000 documents one by one with `insert()` takes about 1300 ms.

| Save one changed field | | PyMongo `bulk_write` | `save_many()` | Beanie 2.4.0, `BulkWriter` | `save()` one by one |
| --- | --- | --- | --- | --- | --- |
| 1000 small | CPU, ms | 4.1 | 87 | 232 | 649 |
| | Total, ms | 34 | 126 | 268 | 1681 |
| 10 small | CPU, ms | 0.6 | 2.0 | 2.5 | 6.7 |
| | Total, ms | 2.7 | 4.7 | 5.0 | 16.3 |

Here PyMongo sends a field that the code already knows has changed, without validating or detecting anything. Beanie uses
`use_state_management`, and does not say when a write does not find its document.
