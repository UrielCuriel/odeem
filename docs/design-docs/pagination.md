---
title: Cursor pagination
description: "page(), with a total order and a cursor that comes from the client"
author: Claude, for Uriel
created: 2026-12-25
updated: 2026-12-29
status: Implemented
tags:
  - queries
---

# Cursor pagination

- Approved by Uriel (2026-12-28)
- Date: 2026-12-25
- Evidence: `packages/odeem/tests/test_pages.py`, against MongoDB 6 and 8 (A18)

## Decision

```python
query = Note.find().where(Note.open.eq(True)).sort(Note.created_at.desc())
page = await query.page(20)
page = await query.page(20, page.next)   # None on the last one
total = await query.count()              # same filter
```

- The identity is added to the requested order, to make it total. That does not happen with `skip()` and `limit()`: they
  are still available, but can repeat or skip documents.
- The cursor keeps the order values of the last document, as they are in MongoDB. The next page starts after them, even if
  that document no longer exists.
- `null`, missing keys and `NaN` sort as they do on the server.
- The order only accepts fields with a single simple type. Lists, embedded models and unions such as `int | str` are
  rejected, because MongoDB would silently leave out rows.
- `compile_page()` shows the commands without a connection.

## The cursor comes from the client

- Its values never act as operators. A damaged one, or one from another order, fails with `InvalidCursorError`.
- It is neither signed nor encrypted: whoever receives it can read and change the order values, though not the filter.
  That is why a page cannot be sorted by an `Internal()` field.
- It does not remember the filter. Changing it between pages continues from the same position with the new filter.

## Consequences

- If a document's order value changes between two pages, that document may be repeated or missing.
- It only goes forward; there is no previous page and no jump to page N.

## Performance

It needs an index with the filter's fields, those of the order, and `_id` at the end. With it, the cost does not depend on
the position. Medians in ms of a page of 20 over 200,000 documents, with the server on the same machine:

| Order | Position | `page()` | `skip()` and `limit()` |
| --- | --- | --- | --- |
| Descending date | 0 | 0.93 | 0.84 |
| Descending date | 100,000 | 1.07 | 27.4 |
| Descending date | 185,000 | 1.05 | 49.2 |
| Number with `null`, descending | 100,000 | 1.12 | 35.4 |
| Number and date, ascending | 185,000 | 1.29 | 53.0 |

On the first page, `page()` costs a few tenths more because of the cursor and the extra document.

The first version looked for the `null`s inside the same `$or`. MongoDB then sorted everything that was left: 241 ms at
position 100,000. The `null`s now go in another query, which is only sent when the page is not full, so there may be more
than one command at the end of the traversal. A test fixes that a page only reads the documents it returns.
