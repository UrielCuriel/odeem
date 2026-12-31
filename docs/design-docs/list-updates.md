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
- Evidence: prototypes of the commands and of the signatures, on MongoDB 6.0, 7.0 and 8.3. The feature is not written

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

| Field | The three methods |
| --- | --- |
| `list[X]`, `tuple[X, ...]`, and those that may be `None` | Yes |
| `set[X]`, `frozenset[X]` | Error, for now |
| `tuple[X, Y]`, a dict, anything else | Error |

**Sets are left for a design of their own.** Odeem stores a set as a list in a fixed order, and `eq()` compares the
whole list. `add_to_set()` adds at the end, so `where(Order.labels.eq({"a", "b"}))` stops finding the document. Besides,
what MongoDB takes as equal is not what a Python set does: with a case-insensitive collation `"A"` and `"a"` are one
item, and in Python `1` and `True` are. Order, equality and length have to be decided together. Until then, a set is
assigned whole.

### What is stored afterwards

Checked in MongoDB 6, 7 and 8:

| Stored | `push()` | `add_to_set()` | `pull()` |
| --- | --- | --- | --- |
| A list | One more item | One more, or the same | Without the equal items |
| Nothing | A list with the item | A list with the item | Nothing |
| `null`, or not a list | Error of MongoDB | Error of MongoDB | Error of MongoDB |

- **With `null`, the error stays**, as in `inc()`. The alternatives are to skip the document without a word, or to turn
  a `null` into a list that nobody asked for. For a field that may be `None`, there are two atomic steps: `where(...,
  Order.tags.eq(None)).set(Order.tags, [])`, and then `push()`.
- `many()` stops at the first `null`, and the documents before it stay changed, unless it is in a transaction. To avoid
  it, add `Order.tags.ne(None)` to `where()`.
- **A missing field starts empty, not from the default of the model.** With a default of `["new"]`, a stored document
  without the field reads as `["new"]`, and after `push("p1")` as `["p1"]`. It is the same limit as in `inc()`.
- Inside an embedded model that may be absent, the condition of [partial updates](partial-updates.md) applies as it is.

### When two items are equal

MongoDB compares the stored values: `1` and `1.0` are equal, and `1` and `true` are not. **It uses the collation of the
collection**: if it ignores case, `add_to_set("a")` adds nothing to `["A"]`, and `pull("a")` removes the `"A"`. Without
a collation, which is the default, they are different.

**An embedded model is compared whole: the same fields, in the same order.** An item stored before its model got a new
field does not have it, so it is not equal to the same item built today: `add_to_set()` adds it again, and `pull()` does
not remove it. The same goes for items that another program wrote in another order. For embedded models, the reliable
way to remove is by one of their fields: see [Removing by a condition](#removing-by-a-condition).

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
  match. MongoDB calculates the length that the change would leave, so `add_to_set()` with an item that a full list
  already has still matches, and so does removing one that is not there. A `null` does not match. A missing list counts
  as empty when adding; when removing, it always matches, because nothing changes.
- The type of the stored value is checked in an explicit branch before measuring it, because MongoDB does not promise
  the order in which it evaluates an `$and`. The value travels inside `$literal`: a text such as `"$total"`, or a
  document with keys like operators, is never read as an expression. A document that does not meet the condition is not
  written.
- Without `limits=`, a `null` is an error of MongoDB, and with `"check"` that document is skipped. The difference is
  deliberate, and the same as in `inc()`.
- `limits="ignore"` writes anyway, and the document may then fail to be read.
- The condition gave the exact length in the 47 064 cases tried in each version: 53 values of every type, against 74
  stored documents, with no collation and with three. They include `NaN`, equal numbers of different types, nested lists
  and a missing field. It never matched a `null`, a text, a number or a document in place of the list.
- 50 simultaneous `push()` on a list with `max_length=20` left exactly 20, in the three versions.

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

[Upserts](upsert.md) keep their rules, in `upsert_many()` too: they reject `limits="check"`, and a change inside an
embedded model that may be missing. A document that exists and does not meet a condition would be taken as absent.

`push()` and `add_to_set()` work with `or_insert()` when the list of the document to insert is empty or missing, which
is the usual case: the new document ends with a list of one item. That whole document is validated with the changes on
top, `min_length`, `max_length` and model validators included, even with `limits="ignore"`.

The rest is an error when it compiles, so nothing is sent, not even the other upserts of `upsert_many()`:

- **The list of the document to insert has items, or is `None`.** MongoDB would start from nothing and not from it.
- **The same upsert needs a pipeline**, because an `inc()` in it does not start at 0. `$push` and `$addToSet` do not
  exist there. The error says so, and that the counter and the list can be changed in two steps.
- **`pull()`**, because it would leave the new document without the list.

Writing the three as expressions of a pipeline would allow all of it. It needs the same equality, checks and handling of
values as the operators, so it is left until someone needs it.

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
- **An update pipeline instead of the operators.** It would accept `null` and any upsert, but it makes every update that
  uses it different from the rest, and hides a `null` that the caller may not expect.
- **`pull()` with `$pull` and `$eq`.** In a list that mixes texts and lists, removing `"a"` also removed `["a", "b"]`.
  `$pullAll` did not.
- **Adding `max_length` to every filter without asking.** Rejected for `inc()` for the same reason: `matched=0` would
  get a second meaning without the call saying so.

## Typing

A prototype of the signature passes in Pyright, mypy and ty. The three accept lists, tuples, optional ones and unions of
embedded models, and reject the 9 mistakes tried: an item of another type, `None`, a whole list, a set, a field that is
not a list, and one of another model.

## Performance

Adding an item of 91 bytes, median of 7 rounds of 20, on this container and only indicative:

| Items in the list | Read and `save()` | `push()` | With `limits="check"` |
| ---: | ---: | ---: | ---: |
| 10 | 2.7 ms | 1.3 ms | 1.6 ms |
| 1000 | 24.1 ms | 1.5 ms | 1.8 ms |

A very long list, with items of about 60 bytes and nothing equal to the value, in milliseconds. Each cell is the lowest
and highest median of the three versions:

| Items | `push()` | with check | `add_to_set()` | with check | `pull()` | with check |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1000 | 1.1 – 1.2 | 1.4 – 1.6 | 1.1 – 1.5 | 1.4 – 1.7 | 0.6 – 0.9 | 1.3 – 1.6 |
| 20 000 | 5.7 – 8.2 | 7.3 – 11.3 | 6.9 – 10.8 | 11.9 – 19.2 | 2.3 – 3.1 | 9.3 – 10.1 |

The check of `add_to_set()` and `pull()` goes through the list once more, so its cost grows with it. Only the calls that
ask for it pay. The size of a document, 16 MB, is the bound of all of them.

With 1000 items, `save()` reads and sends 88 kB each time. All the other figures are commands sent with PyMongo, so they
do not include what Odeem adds to compile it. The implementation has to measure that, and show with `benchmarks/run.py`
that the other updates cost the same. What applies to each field is resolved once per model.

## Compatibility

Nothing that works today changes.

## Out of scope

- Changing one item of a list ([issue 84](https://github.com/UrielCuriel/odeem/issues/84)). These methods take a field
  reference, so if that design adds a reference to one item, a list inside it can use them without another method.
- `set[X]` and `frozenset[X]`, as explained above.
- Several values in one call. It can be added to these methods without breaking them.
- Adding at a position, sorting, and keeping only the last N items. `max_length` rejects the new item, and does not
  remove the oldest one.

## Questions for the reviewer

1. Should a rule about the length use the same `limits="check"` and `limits="ignore"` as `inc()`? Recommended: yes.
2. Should `null` stay an error? Recommended: yes.
3. Is it enough that an upsert only accepts them when the new list is empty, and without a counter that starts
   elsewhere? Recommended: yes, for now.
4. Should `pull_where()` be part of this design, as a second pull request? Recommended: yes. Without it, removing an
   embedded model needs all of its fields.

The review of the pull request agreed with the four, on condition that sets are left out and that upserts and conditions
follow the rules above. The final approval is pending.

## Acceptance tests

On MongoDB 6, 7 and 8:

- Two processes that add to the same list: both items are kept. The same with `Revision()`, and an outdated `save()`
  afterwards fails.
- The tables of this document, row by row, with `one()`, `many()`, `one_and_return()` and a transaction, checking what
  is stored.
- Embedded models, unions, enums, `Ref`, dates, nested lists, BSON names, a list inside an embedded model that may be
  absent, and a base model with `Kind()`. Unions of `bool` and `int`.
- `eq()` and `contains()` before and after each change, and reading and saving the result.
- A value that starts with `$`, and one with the shape of an operator, are stored and compared as they are.
- The length that `limits="check"` predicts against the one that the change leaves, over generated values and with
  several collations; the limit, one before and one after; duplicates; and a stored `null`, text, number or document. A
  condition that is not met writes nothing. 50 simultaneous changes.
- Upserts that insert and that find the document, combined with `set()`, `unset()` and `inc()`. The rejected ones send
  nothing, also in an `upsert_many()` where the others are correct. A new document that breaks a limit or a model
  validator is rejected.
- A set is rejected by the three methods.
- Errors name the model and the path, never the value.
- The typing cases, in `research/p0/typing/cases/attr.py`.
- Updates that do not use these methods compile to the same command as before, and the cost with long lists.
