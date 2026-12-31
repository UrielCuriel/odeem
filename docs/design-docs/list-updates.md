---
title: Adding to and removing from a list
description: "push(), add_to_set() and pull(): change a list in MongoDB without reading it or sending it whole"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: In Review
tags:
  - writes
---

# Adding to and removing from a list

- Requested in [issue 83](https://github.com/UrielCuriel/odeem/issues/83)
- Builds on [partial updates](partial-updates.md), whose guarantee and `limits=` it keeps
- Evidence: prototypes of the commands and of the signatures, on MongoDB 8.3. No code of the feature is written

## Problem

An update can replace a list, but not change it. To append one item, the guide says to assign the whole field. If two
processes read the same list and each one adds an item with `save()`, the last one wins and the other item is lost, with
no error. `Revision()` turns the loss into an error, but then each append needs a read, a retry and sending the whole
list.

MongoDB does this in one atomic step. Without it in Odeem, the way out is PyMongo, which loses the validation, the
encoding, `UpdatedAt()` and `Revision()`.

## Proposal

Three methods of `Update`:

```python
order = Order.update().where(Order.id.eq("a"))

await order.push(Order.tags, "p1").one()        # adds it at the end
await order.add_to_set(Order.tags, "p1").one()  # adds it if no item is equal
await order.pull(Order.tags, "p1").one()        # removes every item that is equal
```

They are changes like `set()` and `inc()`. They combine with them, work with `one()`, `many()`, `one_and_return()` and
transactions, and reach a list inside an embedded model with `at()`. They update `UpdatedAt()` and `Revision()`.

### The value

- It has the type of the item, not of the list. For type checkers too.
- `push()` and `add_to_set()` validate it with everything the item declares, and encode it like any other value:
  embedded models, unions, enums and `Ref` included.
- `pull()` only checks its type, like a condition of `where()`. This way it can remove an item that a newer constraint
  no longer allows.
- A list is one value: in a `list[list[int]]`, `push(field, [1, 2])` adds one item.
- It never becomes an operator. `$pull` reads a document as a condition, so `pull()` compiles to `$pullAll`, which only
  compares.

### Which fields

| Field | `push()` | `add_to_set()`, `pull()` |
| --- | --- | --- |
| `list[X]`, `tuple[X, ...]`, and those that may be `None` | Yes | Yes |
| `set[X]`, `frozenset[X]`, and those that may be `None` | Error: it could store a duplicate | Yes |
| `tuple[X, Y]`, a dict, anything else | Error | Error |

A set is stored as a list, in a fixed order. `add_to_set()` adds at the end, so the order is no longer that one. Reading
and `save()` do not notice, but `where(Order.labels.eq({"a", "b"}))` compares the whole list, order included, and stops
finding the document. The guide will say to use `contains()` for sets that
change this way; today it only accepts lists, and [issue 87](https://github.com/UrielCuriel/odeem/issues/87) fixes it.

### What is stored afterwards

Checked in MongoDB 8:

| Stored | `push()` | `add_to_set()` | `pull()` |
| --- | --- | --- | --- |
| A list | One more item | One more, or the same | Without the equal items |
| Nothing | A list with the item | A list with the item | Nothing |
| `null`, or not a list | Error of MongoDB | Error of MongoDB | Error of MongoDB |

- **With `null`, the error stays**, as in `inc()`. The alternatives are to skip the document without a word, or to turn
  a `null` into a list that nobody asked for. For a field that may be `None`, there are two atomic steps:
  `where(..., Order.tags.eq(None)).set(Order.tags, [])`, and then `push()`.
- `many()` stops at the first `null`, and the documents before it stay changed, unless it is in a transaction. To avoid
  it, add `Order.tags.ne(None)` to `where()`.
- **A missing field starts empty, not from the default of the model.** With a default of `["new"]`, a stored document
  without the field reads as `["new"]`, and after `push("p1")` as `["p1"]`. It is the same limit as in `inc()`.
- Inside an embedded model that may be absent, the condition of [partial updates](partial-updates.md) applies as it is.

### When two items are equal

MongoDB compares the stored values: `1` and `1.0` are equal, and `1` and `true` are not. **An embedded model is compared
whole: the same fields, in the same order.** An item stored before its model got a new field does not have it, so it is
not equal to the same item built today: `add_to_set()` adds it again, and `pull()` does not remove it. The same goes for
items that another program wrote in another order. For embedded models, the reliable way to remove is by one of their
fields: see [Removing by a condition](#removing-by-a-condition).

### Limits on the length, and validators

The rule is the one approved for `inc()`: if the change can break a rule of the field, it does not compile until the
call says what to do.

| Rule of the list | Needs `limits=` |
| --- | --- |
| None, or only rules about each item | No |
| `max_length` | `push()` and `add_to_set()` |
| `min_length` | `pull()`. Also the other two, if the field may be missing and one item is not enough |
| A validator of the whole list | All three, and only `"ignore"` |

- `limits="check"` adds the condition to the filter: a document where the list would end outside its limits does not
  match. MongoDB calculates the length that the change would leave, so adding an item that a full set already has still
  matches, and so does removing one that is not there. A `null` does not match. A missing list counts as empty when
  adding; when removing, it always matches, because nothing changes.
- `limits="ignore"` writes anyway, and the document may then fail to be read.
- The condition gave the exact length in the 8256 cases tried: 43 values of every type, `NaN` and equal numbers of
  different types included, against 64 stored documents.
- 50 simultaneous `push()` on a list with `max_length=20` left exactly 20.

A `@field_validator` or a `@model_validator` rejects the update, as in any other partial update.

### Knowing whether anything changed

`matched` and `modified` mean the same as today. In a model with `UpdatedAt()` or `Revision()`, `modified` is 1 even if
the item was already there, because those fields change. To know, or to leave the document untouched, ask in `where()`:

```python
result = await order.where(~Order.tags.contains("p1")).push(Order.tags, "p1").one()
result.matched  # 0: it was already there, or the order does not exist
```

### Two changes to the same list

They are a `ConflictingUpdateError`, as with any other field, because MongoDB rejects them. That includes two `push()`.

### Upserts

`push()` and `add_to_set()` work with `or_insert()` when the list of the document to insert is empty or missing, which
is the usual case: the new document ends with a list of one item. Otherwise it is an error when it compiles:

- If that list has items or is `None`, MongoDB would start from nothing and not from it. Combining them needs a
  pipeline, as in counters that do not start at 0. It can be added later.
- `pull()` always is, because it would leave the new document without the list.

### Removing by a condition

Removing a member by its identifier, without knowing the rest of its fields, is as common as removing a text:

```python
await order.pull_where(Order.items, Item.sku.eq("x")).one()
# {"$pull": {"items": {"$and": [{"sku": {"$eq": "x"}}]}}}
```

- The conditions are those of [`matches()`](conditions-on-one-item.md): one item meets all of them, and in a union the
  variant is added.
- It removes every item that meets them.
- With `min_length`, it only accepts `limits="ignore"`.

It is a second pull request, after the code of `matches()`, which it reuses. The first three methods do not wait for it.

## Alternatives

- **`save()` finding out by itself that an item was added.** It only sees two lists. It cannot tell an addition from a
  replacement, nor what to do if another process changed the list too.
- **An update pipeline instead of the operators.** It would accept `null` and any upsert, but it makes every update
  that uses it different from the rest, and hides a `null` that the caller may not expect.
- **`pull()` with `$pull` and `$eq`.** In a list that mixes texts and lists, removing `"a"` also removed `["a", "b"]`.
  `$pullAll` did not.
- **Adding `max_length` to every filter without asking.** Rejected for `inc()` for the same reason: `matched=0` would
  get a second meaning without the call saying so.

## Typing

A prototype of the signature passes in Pyright, mypy and ty. The three accept lists, tuples, sets, optional ones and
unions of embedded models, and reject the 11 mistakes tried: an item of another type, `None`, a whole list, a set in
`push()`, a field that is not a list, and one of another model.

## Performance

Adding an item of 91 bytes, median of 7 rounds of 20, on this container and only indicative:

| Items in the list | Read and `save()` | `push()` | With `limits="check"` |
| ---: | ---: | ---: | ---: |
| 10 | 2.7 ms | 1.3 ms | 1.6 ms |
| 1000 | 24.1 ms | 1.5 ms | 1.8 ms |

With 1000 items, `save()` reads and sends 88 kB each time. The two last columns are the command sent with PyMongo, so
they do not include what Odeem adds to compile it. The implementation has to measure that, and show with
`benchmarks/run.py` that the other updates cost the same. What applies to each field is resolved once per model.

## Compatibility

Nothing that works today changes.

## Out of scope

- Changing one item of a list ([issue 84](https://github.com/UrielCuriel/odeem/issues/84)). These methods take a field
  reference, so if that design adds a reference to one item, a list inside it can use them without another method.
- Several values in one call. It can be added to these methods without breaking them.
- Adding at a position, sorting, and keeping only the last N items. `max_length` rejects the new item, and does not
  remove the oldest one.

## Questions for the reviewer

1. Should a rule about the length use the same `limits="check"` and `limits="ignore"` as `inc()`? Recommended: yes.
2. Should `null` stay an error? Recommended: yes.
3. Is it enough that an upsert only accepts them when the new list is empty? Recommended: yes, for now.
4. Should `pull_where()` be part of this design, as a second pull request? Recommended: yes. Without it, removing an
   embedded model needs all of its fields.

## Acceptance tests

- Two processes that add to the same list: both items are kept. The same with `Revision()`, and an outdated `save()`
  afterwards fails.
- The tables of this document, row by row and against MongoDB, with `one()`, `many()`, `one_and_return()` and a
  transaction, checking what is stored.
- Embedded models, unions, enums, `Ref`, dates, nested lists, BSON names, a list inside an embedded model that may be
  absent, and a base model with `Kind()`.
- A value with the shape of an operator is stored and compared as it is.
- `limits="check"` at the limit, one before and one after, with duplicates and a missing or `null` list, and 50
  simultaneous changes.
- Upserts that insert and that find the document, and the ones that are rejected.
- Errors name the model and the path, never the value.
- The typing cases, in `research/p0/typing/cases/attr.py`.
- Updates that do not use these methods compile to the same command as before.
