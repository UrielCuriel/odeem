---
title: Saving an instance, and revision
description: "save(), replace() and concurrency control with Revision()"
author: Claude, for Uriel
created: 2026-12-25
updated: 2026-12-29
status: Implemented
tags:
  - writes
---

# Saving an instance, and revision

- Approved by Uriel (2026-12-25)
- Date: 2026-12-25
- Evidence: `packages/odeem/tests/test_save.py`, against a real MongoDB (A05 and A06)

## Decision

```python
note = await Note.find().where(Note.id.eq(note_id)).one()
note.title = "New"
await note.save()      # only what changed
await note.replace()   # the complete document
```

**`save()`** compares the entity with what was read and sends a `$set` with the fields that differ.

- The unit of change is the declared field. An embedded model is compared field by field; a list or a dictionary is
  written whole.
- It only works with instances that come from `find()`, `insert()` or `one_and_return()`. Any other has nothing to be
  compared with, and fails with `NotLoadedError`.
- The complete entity is validated before writing, including `@model_validator`s.
- It never upserts. If the document no longer exists it fails with `NotFoundError`; if the embedded model about to be
  modified has disappeared, with `StaleDocumentError`.
- It does not delete keys. Assigning `None` stores `null`; `update().unset()` removes the key.
- If the transaction is aborted, the instance considers its changes pending again.

**`Revision()`** marks a managed integer that goes up on every write: `save()`, `replace()` and `update()`. If the stored
revision is not the one that was read, `save()` and `replace()` fail with `RevisionConflictError`. There are no retries.
With `default(0)` it can be added to a collection that already has documents.

**`replace()`** overwrites the document, which must exist. It keeps the stored creation date and accepts instances built
by hand, as in a `PUT`. It reads the document, checks it and replaces it only if it is still identical; that is two
commands.

**Keys the model does not declare.** `save()` and `replace()` fail with `UnknownFieldsError` before deleting them, for
example inside the elements of a list. `replace(drop_unknown=True)` allows it on purpose.

## A `@model_validator` requires a revision

With `low <= high`, one write can raise `low` while another lowers `high`. Each is valid on its own, and together they
break the rule. That is why `save()` rejects a model with `@model_validator` that has no `Revision()`. It is the same
criterion that [contracts](contracts-and-creation.md) follow for `update()`.

## Alternatives

- **Writing lists by index:** if another process inserts or removes an element, the wrong one is modified.
- **Making the revision mandatory:** it would prevent saving changes to different fields at the same time.
- **Keeping the state as a Pydantic field or private attribute:** it would change equality between entities.

## Consequences

- `save` and `replace` become reserved names in a `Model`.
- Each entity read keeps the original document in memory. Checking it added about 3 µs to the 17 µs of decoding and
  validating a note with ten fields (a local measurement, only indicative).
- Without `Revision()`, if two instances change the same field the last one wins, with no warning.
- What is written with the raw driver does not raise the revision.
- The state does not survive `pickle`; it does survive `copy` and `model_copy()`.
