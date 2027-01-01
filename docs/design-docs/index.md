---
title: Odeem design docs
description: "The design of each feature, approved before its code is written"
author: Claude, for Uriel
created: 2026-12-29
updated: 2026-12-31
status: Implemented
tags:
  - process
---

# Design docs

Every feature starts here. The order is always the same:

1. A pull request that contains only the design doc, with `status: In Review`.
2. The maintainer approves it and it becomes `Ready for Implementation`. No code is written until then.
3. The pull request with the code changes it to `Implemented`.

What each status means:

- **`Implemented`** means that the code is in the same branch as the document. Pull requests are stacked and merged in
  order, so `main` never describes something it does not have. It does not say that it is published: the changelog of each
  package does.
- If only a part is approved, the document stays `In Review` and says which part.
- Each document says who approved it and when. A prototype written before that is evidence, and never counts as approval.
- Changing a decision that was already approved needs a new approval, and the pull request says what changes. Clarifying it
  does not.

`scripts/test_docs.py` checks that this table agrees with each document, and that the links between documents work.

The overall design is in [DESIGN.md](../DESIGN.md). Architecture decisions, which affect the whole project and are hard to
reverse, go in [`docs/adr/`](../adr/index.md).

| Design doc | Status |
| --- | --- |
| [Contracts and creation](contracts-and-creation.md) | Implemented |
| [Declared indexes and inspection](indexes.md) | Implemented |
| [Saving an instance, and revision](saving-and-revision.md) | Implemented |
| [Explicit references](references.md) | Implemented |
| [Cursor pagination](pagination.md) | Implemented |
| [External filters](external-filters.md) | Implemented |
| [Framework adapters](adapters.md) | Implemented |
| [Bulk writes](bulk-writes.md) | Implemented |
| [Background tasks](tasks.md) | Implemented |
| [Periodic tasks](periodic-tasks.md) | Implemented |
| [Discriminated unions of embedded models](discriminated-unions.md) | Implemented |
| [Inheritance in one collection](inheritance.md) | Implemented |
| [Unknown kinds in the base model](unknown-kinds.md) | Implemented |
| [Conditions on one embedded value](conditions-on-one-item.md) | Implemented |
| [Partial updates that keep the document valid](partial-updates.md) | Implemented |
| [Adding to and removing from a list](list-updates.md) | Ready for Implementation |
| [Aggregations](aggregations.md) | Implemented |
| [Data migrations and seeds](migrations.md) | Implemented |
| [Upsert](upsert.md) | Implemented |
