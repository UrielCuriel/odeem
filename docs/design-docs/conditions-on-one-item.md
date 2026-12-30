---
title: Conditions on one embedded value
description: "Asking for several things of the same item of a list, or of one variant of a union"
author: Claude, for Uriel
created: 2026-12-30
updated: 2026-12-30
status: In Review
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
  lists: `{"$and": [{"payment.kind": …}, {"payment.last4": …}]}`.
- **In a union**, the value is also of the variant the conditions are about. `Order.payment.matches(Card.amount.ne(0))`
  finds only cards.
- All the conditions are about one model. `Card` and `Transfer` together is an error, because no value is both. Two calls
  joined with `|` ask for one or the other.
- `&`, `|` and `~` work inside and outside, and they do not mean the same: `matches(~c)` is "some item does not meet `c`",
  and `~matches(c)` is "no item meets `c`".
- It needs at least one condition.
- `matches()` can go inside another `matches()`, for a list inside an item.

`at()` does not change: whoever uses it gets the same filter as today.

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

The first one also returns 1405 orders that nobody asked for. Queries that do not use `matches()` would compile as now;
the implementation has to show it with `benchmarks/run.py`.

## Out of scope

- Updating the item that matched (`$[item]` and `arrayFilters`). It is the natural next step, with its own design.
- `matches()` in `odeem-filters`, for external clients.
- Dictionaries: MongoDB has no operator for "some key".

## Questions for the reviewer

1. Is one name, `matches()`, right for lists and for single values? Recommended: yes.
2. In a union, should the variant be added without asking? Recommended: yes. Conditions about `Card` that a `Transfer`
   meets are the mistake this avoids, and `at()` is still there for a plain path.

## Acceptance tests

- A list where the conditions are met by different items does not match.
- Two variants with the same path and different types, with `eq`, `ne` and `lt`.
- Negation inside and outside, `|` between variants, and an empty or missing list.
- BSON names, nested lists, a base model with `Kind()`, and values that never become operators.
- `explain` uses both fields of the index.
