---
title: Odeem design docs
description: "The design of each feature, approved before its code is written"
author: Claude, for Uriel
created: 2026-12-29
updated: 2026-12-29
status: Implemented
tags:
  - process
---

# Design docs

Every feature starts here. The order is always the same:

1. A pull request that contains only the design doc, with `status: In Review`.
2. The maintainer approves it and it becomes `Ready for Implementation`. No code is written until then.
3. The pull request with the code changes it to `Implemented`.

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
| [Discriminated unions of embedded models](discriminated-unions.md) | Implemented |
| [Inheritance in one collection](inheritance.md) | Implemented |
| [Data migrations and seeds](migrations.md) | In Review: seeds are not approved yet |
| [Upsert](upsert.md) | In Review |
