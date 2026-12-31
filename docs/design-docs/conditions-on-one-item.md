---
title: Conditions on one embedded value
description: "Asking for several things of the same item of a list, or of one variant of a union"
author: Claude, for Uriel
created: 2026-12-30
updated: 2026-12-31
status: Implemented
tags:
  - queries
---

# Conditions on one embedded value

## Problem

`at()` names a path. With a list, each condition of `where()` can be met by a different item:

```python
Order.find().where(
    Order.attempts.at(Card.last4).eq("4242"),
    Order.attempts.at(Card.amount).gt(990),
)
```

This also finds an order whose card 4242 paid 10, if another attempt was of 1000. It is what MongoDB does with paths, and
today Odeem has no way to ask for the other thing. The only one is to filter again in Python.

With a union there is a second trap. `Order.payment.at(Card.amount).ne(0)` also matches a `Transfer`, because the path
says nothing about the variant.

## Proposal

A method of `FieldRef`, `matches()`, which takes conditions of the embedded model:

```python
Order.find().where(Order.attempts.matches(Card.last4.eq("4242"), Card.amount.gt(990)))
```

```python
{"attempts": {"$elemMatch": {"$and": [
    {"kind": {"$eq": "card"}}, {"last4": {"$eq": "4242"}}, {"amount": {"$gt": 990}}
]}}}
```

- **In a list**, one item meets all of them.
- **In a single embedded model**, that value meets all of them. It compiles to paths, because `$elemMatch` only works on
  lists, plus a condition that there is a value: see "What it matches exactly".
- **In a union**, the value is also of the variant the conditions are about. `Order.payment.matches(Card.amount.ne(0))`
  finds only cards.
- All the conditions are about one model. `Card` and `Transfer` together is an error, because no value is both. Two calls
  joined with `|` ask for one or the other.
- `&`, `|` and `~` work inside and outside, and they do not mean the same: `matches(~c)` is "some item does not meet `c`",
  and `~matches(c)` is "no item meets `c`".
- It needs at least one condition.
- `matches()` can go inside another `matches()`, for a list inside an item.

`at()` does not change: whoever uses it gets the same filter as today.

## What it matches exactly

**`matches()` always means that an embedded value exists, has the shape of the model or the variant, and meets the
conditions.** This is what each form compiles to, where `c` is `Card.amount.eq(5)` and `CARD` is the exact discriminator,
`{"$eq": "card", "$not": {"$type": "array"}}`, the same one that updates use:

| Field | `matches(c)` |
| --- | --- |
| List of a union | `{"p": {"$elemMatch": {"$and": [{"kind": CARD}, c]}}}` |
| List of one model | `{"p": {"$elemMatch": {"$and": [c]}, "$not": {"$elemMatch": {"$type": "array"}}}}` |
| Single union | `{"$and": [{"p": {"$not": {"$type": "array"}}}, {"p.kind": CARD}, c]}` |
| Single model | `{"$and": [{"p": {"$type": "object", "$not": {"$type": "array"}}}, c]}` |

The guards are always outside the negation of a condition and inside the negation of `matches()`:

| Stored in a single union | `matches(c)` | `matches(~c)` | `~matches(c)` |
| --- | --- | --- | --- |
| Card with amount 5 | yes | no | no |
| Card with amount 0 | no | yes | yes |
| Transfer with amount 5 | no | no | yes |
| `null`, or no field | no | no | yes |

So `matches(~c)` and `matches(Card.amount.ne(5))` do not find a payment that is `null` or missing, and `~matches(c)` does,
because it asks for the documents where nothing matches. With a list, an empty one behaves like `null`. A condition about a
field that is missing inside an existing value, such as `Card.note.eq(None)`, matches as with `at()`.

**A nested `matches()` cannot leave its parent.** Inside `$elemMatch`, paths are relative to the item, and the inner one is
compiled with the same rule. Inside a single value, every path gets the prefix of the parent, guards included. A single
value inside an item has its guards inside the `$elemMatch` of that item.

**After `at()`, it is still one value.** `Order.lines.at(Line.address).matches(...)` asks for one line whose address meets
all of them, so every list in the path compiles to its own `$elemMatch`, and every single value to its guard. `at()` does
not add the variant of the steps before, as in any other query.

**Conditions about a base class** of several variants find any of them, if the fields are stored in the same way in all.
Together with one about a single variant, only that one is left.

**Data stored with another shape** never matches; reading it still fails, as today:

| Stored | Expected | Result |
| --- | --- | --- |
| Text or number | List or single value | No match |
| An object | List | No match |
| A list | Single value | No match. Without the guard, two items could meet one condition each |
| `null` inside a list | List | That item does not match |
| A list inside a list | List of a union | That item does not match |
| A list inside a list | List of one model | The document does not match, because of the second guard. Without it, `matches(~c)` would find it |
| Kind `["card"]`, an array | Kind `"card"` | No match. MongoDB would find it with `$eq` alone |
| Kind `1.0` or `Decimal128("1")` | Kind `1` | Matches, as MongoDB compares them, and it is read as that variant |
| Kind `true` or `"1"` | Kind `1` | No match, and reading fails |

`~matches(c)` includes all the rows that do not match.

## Alternatives

- **Making `at()` add the variant.** It changes existing queries silently, and does not solve the case of the list.
- **`any()` for lists and another name for unions.** Two names for one idea: "the embedded value meets this". The type of
  the field already says which of the two applies.
- **Grouping the conditions of `where()` by list automatically.** Asking for two different items is also legitimate, and
  it would stop being possible.

## Typing

A prototype of the signature, with the current `Expr` and `FieldRef`, passes in Pyright, mypy and ty for a list, a union
and an optional union. The three reject a condition of a model that is not in the field.

## Performance

`$elemMatch` lets MongoDB use both fields of a compound index over the list. With paths it can only use the first one,
because the second may be met by another item. Measured on MongoDB 8, with 50 000 documents of 20 items and an index on
`(attempts.last4, attempts.amount)`:

| Query | Found | Documents examined | Time |
| --- | ---: | ---: | ---: |
| Two paths, with `at()` | 1446 | 9062 | 39.1 ms |
| `matches()` | 41 | 89 | 1.3 ms |

The first one also returns 1405 orders that nobody asked for, so the two are not the same question. With equal results:

| Same result | Found | Documents examined | Time |
| --- | ---: | ---: | ---: |
| Two paths, and filtering again in Python | 41 | 9062 | 41.4 ms |
| `matches()` | 41 | 89 | 1.5 ms |
| Lists of one item: two paths | 5 | 521 | 1.54 ms |
| Lists of one item: `matches()` | 5 | 5 | 0.77 ms |

In a single value there is no gain, only the cost of the guards. With an index on `(p.last4, p.amount)`, finding 465
documents goes from 1.86 to 2.01 ms with the guard of a single model, and counting them from 0.69 to 1.19 ms, because the
index alone no longer answers. With a union, counting goes from 1.31 to 1.34 ms once the variant is part of the query.

The guard of a list of one model costs from 0.82 to 0.93 ms in 200 documents found by an index, and nothing measurable in
a scan of 100 000 documents with lists of 10 items (52 ms).

Compiling the conditions of `matches()` takes about 5 µs in a prototype, without the checks of `where()`. Building and
compiling the whole query with two `at()` takes 24 µs. Queries that do not use `matches()` would compile as now;
the implementation has to show it with `benchmarks/run.py`.

## Out of scope

- Updating the item that matched (`$[item]` and `arrayFilters`). It is the natural next step, with its own design.
- `matches()` in `odeem-filters`, for external clients.
- A field that holds either one embedded model or a list of them, `X | list[X]`: it is an error, because each needs a
  different filter.
- The filter of a partial index, where MongoDB does not support it, and `where()` of an upsert, which only takes `eq()`.
- Dictionaries: MongoDB has no operator for "some key".

## Decisions

Uriel approved this design on 2026-12-31, with both recommendations:

1. One name, `matches()`, for lists and for single values.
2. In a union, the variant is added without asking. Conditions about `Card` that a `Transfer` meets are the mistake this
   avoids, and `at()` is still there for a plain path.

## Acceptance tests

- A list where the conditions are met by different items does not match.
- Two variants with the same path and different types, with `eq`, `ne` and `lt`.
- The tables of "What it matches exactly", row by row and against MongoDB: negation inside and outside, `ne()`, `null`,
  missing, an empty list, and each stored shape.
- An array as the discriminator, with one value and with several, in a single value, in a list and in a nested
  `matches()`, with and without negation.
- `&`, `|` and `~` combined, inside one item and between variants.
- A nested `matches()` in which the outer item meets one condition and another item meets the inner one: no match.
- BSON names, nested lists, a base model with `Kind()`, and values that never become operators.
- `explain` uses both fields of the index.
- The same results as filtering in Python over random data, and the cost of compiling, in the pull request.
