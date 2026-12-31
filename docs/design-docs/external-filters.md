---
title: External filters
description: "The JSON document a client filters and sorts with"
author: Claude, for Uriel
created: 2026-12-28
updated: 2026-12-29
status: Implemented
tags:
  - integrations
---

# External filters

- Approved by Uriel (2026-12-28)
- Date: 2026-12-28
- Evidence: `packages/odeem-filters/tests/test_filters.py`, against MongoDB 8 (A16 and A17)

## Context

The first proposal turned each condition into a URL parameter (`?since=…`). Each API invented its own names, and there was
no `or`. Uriel rejected it: an external filter is for clients outside Python, and should make use of the HTTP method
`QUERY` ([RFC 10008](https://datatracker.ietf.org/doc/rfc10008/)), which is safe and idempotent like `GET` and carries a
body like `POST`.

## Decision

**The filter is a JSON document**, the same for any API and any language:

```http
QUERY /notes
Content-Type: application/json

{
  "where": {
    "open": true,
    "or": [
      {"title": {"in": ["Plan", "Notes"]}},
      {"created_at": {"gte": "2026-01-01T00:00:00Z"}}
    ]
  },
  "sort": ["-created_at"],
  "size": 20
}
```

The application declares what it accepts. The type of each value comes from the model, so it is not repeated:

```python
class NoteFilters(PagedFilters[Note]):
    open = filter_by(Note.open.eq)
    title = filter_by(Note.title.eq, Note.title.in_, max_values=20)
    created_at = filter_by(Note.created_at.gte, Note.created_at.lt)
    sort = sort_by(Note.created_at.desc(), Note.title.asc())
```

- Operators: `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in` and `contains`. Groups: `and`, `or` and `not`.
- `NoteFilters.model_json_schema()` describes the whole document, with the type of each operator. It can be used to
  generate clients in other languages.
- `NoteFilters` is a Pydantic model: it works for the body of `QUERY` or `POST`, and with any framework. In a URL, `where`
  is the same JSON as text (`GET /notes?where={"open":true}&sort=-created_at`), without a second syntax. It is the
  alternative for whatever does not support `QUERY` yet.

**The application sets the limits.**

- Declaring the class rejects an internal field (filtering or sorting by it reveals its value), a whole embedded model and
  a reserved name.
- Validation rejects an undeclared field, operator or order, a date without a time zone, a number that does not fit in
  BSON, and an empty group, which would match everything.
- `max_conditions` (20) and `max_depth` (3) limit the document, and `max_values` (100) limits the `in` list. With
  `max_depth = 0` there are no groups.
- `apply()` adds the conditions with `$and`: they never widen what the query already restricts.
- Projection and references cannot be requested. The application decides them with `select()` and `load_refs()`.

**It is a separate package, `odeem-filters`**, because not everyone will use it. It depends on no framework.

## What is left out

| Operator | Reason |
| --- | --- |
| Partial text and regular expressions | A client's pattern can scan the whole collection |
| `between` | It is the same as `gte` and `lte` |
| `nin` | It is the same as `not` with `in` |
| Geographic queries | The core does not have them |
| `where[field][gt]=1` in the URL | It loses the types of the values, and would be a second syntax |

The application can add any of them to its own query.

## Consequences

- With `or`, MongoDB needs an index for each branch. Whoever cannot afford it sets `max_depth = 0`.
- Filter, order and page go in the same class. A parameter of the application's own is declared in it with its type.
- The package uses `odeem` modules that are not stable API yet, such as `odeem.meta`. That is why it requires `odeem<0.2`,
  and the two are tested together.
- Pyright, mypy and ty check the declaration without extra configuration. `filters.where` is a `dict`, with no type per
  field: the application applies it, and does not read it.

## Performance

Whoever declares no filters pays nothing. Validating and compiling a request, compared with a flat Pydantic model and
hand-written `if`s, in microseconds (minimum of 7 series of 5000):

| Request | By hand | `PagedFilters` |
| --- | --- | --- |
| Four conditions and an order | 22.5 | 24.3 |
| Empty document | 6.1 | 9.2 |

The difference is checking the limits and accepting groups, which the hand-written version does not do.
