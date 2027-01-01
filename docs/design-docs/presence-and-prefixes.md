---
title: Conditions on presence and prefixes
description: "exists(), has_value() and starts_with(), also for partial indexes"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: In Review
tags:
  - queries
  - indexes
---

# Conditions on presence and prefixes

## Problem

Three common conditions have no method ([#87](https://github.com/UrielCuriel/odeem/issues/87)). Using PyMongo for them also
gives up typed results and pagination.

1. **Is the field there?** `eq(None)` finds a missing field and a `null`, as in MongoDB, and nothing tells them apart.
2. **Text that starts with a prefix**, for paths and codes.
3. **"Has a value", in a partial index.** `where=~cls.batch.eq(None)` is rejected, because MongoDB does not support it.
   `cls.batch.gt("")` works, but leaves out the empty text, and nobody would guess it.

An application that comes from Beanie has the first two as `Exists` and `RegEx`, and any partial filter as a dictionary.

## Goals

- The three conditions, typed, wherever a condition is accepted: `where()`, `update()`, `delete()`, `matches()` and `at()`.
- A unique index over an optional field, written the obvious way, that MongoDB **also uses to search**.
- Text from a user never becomes a pattern.
- Queries that do not use them compile as now.

## Proposal

```python
Order.note.exists()             # {"note": {"$exists": True}}
Order.batch.has_value()         # {"batch": {"$gte": ""}}
Order.path.starts_with("/a.b")  # {"path": {"$gte": "", "$regex": "^/a\\.b"}}

Index(cls.batch.asc(), unique=True, where=cls.batch.has_value())
```

The opposite is written with `~`, as in the rest of Odeem. There is no `exists(False)`.

| Stored | `exists()` | `eq(None)` | `has_value()` | `eq(None) & exists()` |
| --- | --- | --- | --- | --- |
| No field | no | yes | no | no |
| `null` | yes | yes | no | yes |
| `""`, `0`, `False`, `[]` | yes | no | yes | no |
| Another value of its type | yes | no | yes | no |
| A value of a type the field does not accept | yes | no | no | no |

### `exists()`

It compiles to `$exists`. Odeem stores `None` as `null`, so a field is missing only if it was removed with `unset()`, if the
document is older than the field, or if another program wrote it.

It answers the surprise in the issue. A field added with `default(0)` is read as `0` from old documents, but `eq(0)` does not
find them, because MongoDB does not know the default. The guide will explain it, with the condition that does:

```python
Order.find().where(Order.retries.eq(0) | ~Order.retries.exists())
```

`eq()` will not do it by itself. A default may be a factory, the filter would stop saying what it says, and with
`ne()` and ranges every query on a field with a default would pay for it.

### `has_value()`

It means that the field holds a value of its type, which is not `null`. It compiles to **"at least the lowest value of the
type"**, and not to `$type`, which is what the issue suggests. MongoDB only compares values of the same kind, so `$gte: ""`
finds every text, the empty one included, and nothing else.

The reason is the index. For a partial index to be used, MongoDB has to deduce that the query only wants documents that
are in it. From `batch = "b7"` it deduces `batch >= ""`, but not that `batch` is of type `string`:

| `where` of the index | Accepts it | Unique | Used by `eq`, `in_`, `gt` |
| --- | --- | --- | --- |
| `$gt: ""`, today's workaround | yes | not for `""` | yes, except `eq("")` |
| `$type: "string"` | yes | yes | **no: it reads the whole collection** |
| `$gte: ""`, proposed | yes | yes | yes |

With `$type` the index would only reject duplicates, and every search by `batch` would be a full scan without any warning.
The results are the same in MongoDB 6, 7 and 8.

| The field stores | Compiles to |
| --- | --- |
| Text | `{"$gte": ""}` |
| `int` | `{"$gte": -Infinity}` |
| `float`, `Decimal` | `$or` of `{"$gte": -Infinity}` and `{"$eq": NaN}`, because `NaN` is a value and is not above anything |
| `bool` | `{"$gte": False}` |
| `datetime` | `{"$gte": datetime(1, 1, 1, tzinfo=UTC)}`, the first one that Python can read |
| `ObjectId` | `{"$gte": ObjectId("000000000000000000000000")}` |
| `UUID`, `bytes` | `{"$gte": b""}` |
| An embedded model or a `dict` | `{"$gte": {}}` |
| A list, `set` or `tuple` | `{"$gte": []}` |

- An enum and a `Literal` use the types of their values, and a `Ref` that of the identity.
- A union of several is the `$or` of its members, without repeating them.
- What decides is how the type is stored. If [#100](https://github.com/UrielCuriel/odeem/pull/100) is approved, a `date`
  will be like a `datetime`, and a URL like text.
- With `Any`, or a type whose stored form Odeem does not know, it is an `InvalidQueryError`. `~field.eq(None)` still works
  outside an index.

The value is resolved once for each field, not in each query.

### `starts_with()`

It takes text, and always escapes it: `starts_with("a.b")` does not find `"axb"`. It distinguishes upper and lower case. It is
an anchored `$regex`, for which MongoDB reads only that part of an index.

- **`$gte: ""` changes no result**, because whatever starts with a prefix is text. It is there so that MongoDB can use an
  index limited by `has_value()`: with `$regex` alone, it reads the whole collection.
- **Only for `str` and `str | None`.** On a number, a list, an enum or a `Literal` it is a type error, and an
  `InvalidQueryError` when it compiles. For a list of embedded models, `at()` and `matches()` reach the text inside.
- The empty prefix finds every text, as in Python, and not `null`.
- A null character is written as `\x00` in the pattern, because MongoDB rejects it as it is.
- MongoDB rejects patterns of about 32 KB or more, with its own error.

A free regular expression is not included. It can be expensive, and it is a risk with text from outside.

### Through a list

With `at()`, a condition is met if some item meets it, as always. So the opposites are not what they seem:

| `items` | `at(Item.sku).has_value()` | `~at(Item.sku).eq(None)` | `~at(Item.sku).exists()` |
| --- | --- | --- | --- |
| Every item has a `sku` | yes | yes | no |
| One has it and another does not | yes | no | no |
| Empty list | no | yes | yes |
| No field | no | no | yes |

`has_value()` is "some item has one", and `~eq(None)` is "no item lacks it".

### In a partial index

`exists()` and `has_value()` are accepted. `~exists()` and `starts_with()` are rejected with `InvalidIndexError`, because
MongoDB does not support them there. The guide will say what else to know:

- **`has_value()` is for a single value.** On a list, `contains()` cannot use such an index. It can use one with `exists()`.
- **A partial index filters documents, not items.** In a unique index over `items.sku`, two documents that each have an item
  without `sku` still collide.
- **To sort by the field with that index**, the query has to include `has_value()`. Otherwise MongoDB cannot leave out the
  rest.

## Alternatives

- **`$type` for `has_value()`.** Clearer to read, but the index would not be used to search. See above.
- **`$type` in `where()` and `$gte` in an index.** The query `where(batch.has_value())` would then not use its own index.
- **Translating `~eq(None)` into this inside an index.** Through a list they mean different things, and `compile()` would show
  one filter in a query and another in an index.
- **`is_null()` and `is_missing()`.** They are `eq(None) & exists()` and `~exists()`. Two more names for little.
- **A range for `starts_with()`**, from `"/a"` to `"/b"`. It is as fast (2.8 and 2.7 ms), but it needs a rule for the last
  character, two items of a list could meet one end each, and in a collection with a collation it finds `"/A2"` for `"/a"`.
- **Range and `$regex` together for every case.** Nothing is gained over `$gte: ""`.

## Typing

A prototype of the three signatures passes in Pyright, mypy and ty, with `str`, `str | None`, `Annotated[str, ...]` and
`at()`. The three reject `starts_with()` on `int`, `list[str]`, a `StrEnum` and a `Literal`, and a prefix that is not text.

## Performance

200 000 documents in MongoDB 8, median of a local client. A tenth of them have a `batch`.

| Search by `batch`, one result | Documents examined | Time | Size of the index |
| --- | ---: | ---: | ---: |
| Partial index with `$type` | 200 000 | 42.0 ms | 244 KB |
| Partial index with `has_value()` | 1 | 0.57 ms | 244 KB |
| Index over everything | 1 | 0.40 ms | 852 KB |

| `starts_with()`, 400 results | Documents examined | Time |
| --- | ---: | ---: |
| Without an index | 200 000 | 66.3 ms |
| With an index | 400 | 2.7 ms |

- `~exists()` uses a normal index, and reads only the documents without the field and those with `null`. With a sparse index
  it reads the whole collection.
- In a collection with a collation, `starts_with()` still compares exactly, but the index does not narrow by prefix.
- Building and compiling a query in the prototype takes 6.5 µs with `exists()`, 7.0 µs with `starts_with()` and 7.5 µs with
  `has_value()`, against 7.4 µs with `eq()`. It leaves out the check of the type, which is resolved once per field. The
  pull request with the code has to show these numbers again, and that the other queries do not change.

## Out of scope

- `contains()` on a `set`, `frozenset` or `tuple`, from the same issue: it is already in `main` (#94).
- Free regular expressions, ignoring case, and "ends with" or "contains this text", which cannot use an index well.
- `odeem-filters`. `filter_by()` rejects the three until it declares them, so nothing is exposed by accident. A prefix is
  useful for a client, but it needs its own limits.
- `or_insert()`. Its `where()` only takes `eq()`, and it does not accept partial unique indexes, not even one with
  `has_value()`. That one could be accepted when the value is not `None`, but it changes the approved design of
  [upsert](upsert.md).

## Decisions for the reviewer

1. `has_value()` compiles to the lowest value of the type instead of `$type`, so that its index is also used to search.
2. `eq(0)` does not add the documents without the field by itself. The guide explains how to ask for them.
3. `odeem-filters` stays out of this change.

## Acceptance tests

Against real MongoDB 6, 7 and 8:

- The tables of stored values and of lists, row by row.
- `has_value()` for each type of the table, with its lowest value, `NaN`, `null`, no field, and a value of another type.
- For each type that is a single value, a unique index with `has_value()` accepts several documents without a value, rejects
  a duplicate, and `explain()` shows that `eq()` uses it. `starts_with()` uses it too.
- `inspect_indexes()` finds such an index equivalent after creating it, for each type.
- `starts_with()` gives the same as `str.startswith()` with special characters, line breaks, accents, emoji, null characters
  and the empty prefix, with and without an index.
- The three inside `matches()`, through `at()`, with `~`, with BSON names, and in a model with `Kind()`.
- The errors: wrong type of field, `Any`, `~exists()` and `starts_with()` in an index, and `filter_by()`.
- The typing cases, in `research/p0/typing/cases/attr.py`.
