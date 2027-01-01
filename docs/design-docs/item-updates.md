---
title: Changing one item of a list
description: "each(): change the items of a list that meet some conditions, without sending the list"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: In Review
tags:
  - writes
---

# Changing one item of a list

- Requested in [issue 84](https://github.com/UrielCuriel/odeem/issues/84)
- Builds on [`matches()`](conditions-on-one-item.md) and on [partial updates](partial-updates.md), whose guarantee it
  keeps
- Evidence: prototypes of the commands and of the signatures, on MongoDB 6.0, 7.0 and 8.3. The feature is not written

## Problem

Changing one field of one item means sending the whole list. Two processes that change different items overwrite each
other, unless every write is a read and a retry with `Revision()`:

```python
Order.update().where(Order.id.eq("a")).set(Order.items.at(Item.n), 5)
# InvalidQueryError: Order.items.n: an update cannot write inside the items of 'items'; assign the whole field
```

The error is right, because the call does not say which item. There is no way to say it. MongoDB has `arrayFilters` for
this, but going to PyMongo loses the validation, the encoding, `UpdatedAt()` and `Revision()`.

## Proposal

A method of the field reference, `each()`, which takes the same conditions as `matches()`:

```python
await (
    Order.update()
    .where(Order.id.eq("a"))
    .set(Order.items.each(Item.sku.eq("x")).at(Item.n), 5)
    .one()
)
```

```python
filter = {"$and": [
    {"_id": {"$eq": "a"}},
    {"items": {"$elemMatch": {"$and": [{"sku": {"$eq": "x"}}]}, "$not": {"$elemMatch": {"$type": "array"}}}},
]}
update = {"$set": {"items.$[i0].n": 5}}
array_filters = [{"$and": [{"i0": {"$type": "object", "$not": {"$type": "array"}}}, {"i0.sku": {"$eq": "x"}}]}]
```

- **Every item that meets the conditions changes**, not only the first one. The name says it. To change a single one,
  ask for something that identifies it.
- **A document where no item meets them does not match**: `matched` is 0 and nothing is written.
- It works in `set()`, `unset()` and `inc()`, and in [`push()`, `add_to_set()`, `pull()` and
  `pull_where()`](https://github.com/UrielCuriel/odeem/pull/97) for a list inside the item, with `one()`, `many()`,
  `one_and_return()` and transactions.
- It needs at least one condition, like `where()`.
- `at()` does not change, and without `each()` it is still an error.

### What can be written

| Change | Result |
| --- | --- |
| `set(Order.items.each(c).at(Item.n), 5)` | One field of the item |
| `set(Order.items.each(c), Item(...))` | The whole item, validated with everything that it declares |
| `inc(Order.items.each(c).at(Item.n), 1)` | A sum in MongoDB |
| `unset(Order.items.each(c).at(Item.note))` | Without the key, if the field is not required |
| `push(Order.shipments.each(c).at(Shipment.events), event)` | One more event, in that shipment |
| `set(Order.shipments.each(c).at(Shipment.events).each(d).at(Event.done), True)` | An item of a list inside an item |
| `unset(Order.items.each(c))` | Error. MongoDB would leave a `null` in its place. To remove it, `pull_where()` |

The list can be `list[X]` or `tuple[X, ...]`, may be `None`, and can be inside an embedded model. A dict, a list of
lists and a list of texts or numbers are an error: there is no field to ask about.

### No item meets the conditions

MongoDB reports the document as matched, and with `UpdatedAt()` or `Revision()` also as modified, though the item was
not there. And if the list is missing or `null`, it fails. So Odeem adds to the filter that some item meets the
conditions, exactly as `matches()` compiles it. The filter and the write are one atomic step.

| Stored in `items` | Only `arrayFilters` | `each()` |
| --- | --- | --- |
| A list with one or more that meet them | They change | They change |
| A list with none, or empty | `matched=1`, and the date changes | `matched=0` |
| Nothing, `null`, or not a list | Error of MongoDB | `matched=0` |
| Also has a `null`, a text or a number | Error with some conditions, such as `ne()` | Those are left as they are |
| Also has another list inside | Error of MongoDB if it meets them | Those are left as they are in a union. In a list of one model, `matched=0`, as in `matches()` |

`matched=0` does not tell a missing order from a missing item, as with any two conditions of `where()`. `many()` skips
the documents without the item. How many items changed is not known: MongoDB does not say it.

### Which items, exactly

Those for which `matches()` is true with the item alone. In a union, the variant is added from the conditions and from
the field that is written, so `Order.payments.each(Card.amount.gt(0)).at(Card.note)` never touches a `Transfer`, and
conditions about one variant with a field of another are an error.

It was compared in 35 812 items per version, with random conditions with `&`, `|`, `~`, `null`, missing fields, unions,
BSON names and a `matches()` inside. The ones that changed were always the expected ones. The guard on the item is
needed in a union too: without it, a list inside the list met the condition on the variant, and the update failed.

Values travel as in `where()`, with an explicit operator, and the collation of the collection applies to both filters.

### A list inside an item

The filter of the outer item also asks that some inner item meets its conditions. Without that, two shipments with the
same code where one has no events made the whole update fail. With it, the second one is changed and the first is left
as it is.

### Several changes at once

- **With the same conditions**, they are about the same items, and an item gets all the changes or none. Conditions are
  compared as they are stored, so `1` and `True` are different.
- **With different conditions**, each one changes its own items, and the document has to have some for each. All of them
  look at the list as it was before the update.
- If two different conditions meet in one item and write the same path, MongoDB rejects that document and writes nothing
  in it. Odeem cannot know before sending it. `many()` stops there, and the documents before it stay changed, unless it
  is in a transaction.
- Changing the list and one of its items in the same update is a `ConflictingUpdateError`, as is the same path twice
  with the same conditions.

## The document stays valid

The rules of [partial updates](partial-updates.md), applied to the item:

| Rule | What happens |
| --- | --- |
| Constraints of the field that is written | Checked, as in any `set()` |
| A validator of the list, or a `@field_validator` of its field | Error: assign the whole list |
| A validator around the item, as in `list[Annotated[Item, ...]]`, or a `@model_validator` of the item | Error when writing inside it. Assigning the whole item runs them |
| A `@model_validator` of the document | Error, unless `without_model_validators()` is used |
| Length of the list | Not affected: no item is added or removed |
| An embedded model inside the item that may be absent | The item where it is absent does not count as one that meets the conditions |

### Increments with a limit

Stock that cannot go below zero is the usual case:

```python
order.inc(Order.items.each(Item.sku.eq("x")).at(Item.n), -1, limits="check")
```

`limits=` is asked for in the same cases as in `inc()` today. With `"check"`, the limit becomes one more condition on
the item: one that would leave the limits is not changed, and if there is no other, the document does not match.

**`"check"` only accepts `int` here.** MongoDB does not allow `$expr` in `arrayFilters`, so it cannot calculate the sum,
and Odeem compares the stored value with the limit minus the increment. With integers it is the same: it agreed in the
13 680 cases tried in each version, with values stored as `int`, `long`, `double`, `Decimal128` and other types. With
`float` it is not always, as measured for `inc()`. For `float` and `Decimal`, `"check"` is an error that says so, and
`"ignore"` or `Revision()` are left.

300 simultaneous decrements over 10 items with 20 units each: exactly 200 matched, and the 10 ended at 0.

For the length of a list inside an item, `push()`, `add_to_set()` and `pull()` ask for `limits=` in the cases of their
own design, and here they only accept `"ignore"`: the exact length needs `$expr` too.

### Upserts

`each()` with `or_insert()` is an error when it compiles, in `upsert_many()` too. The new document would need the item,
and the condition cannot be in the filter of an upsert, as already decided for the others that keep the document valid.

## Alternatives

- **`matched=1` when there is no item, as MongoDB does.** It is easy to take for success, and the issue asks to avoid
  it.
- **Asking to repeat the condition in `where()`** with `matches()`. It works, but forgetting it is silent, and with a
  missing list it is an error of MongoDB.
- **The positional `$`.** It changes only the first item, and which one depends on the rest of the filter. It does not
  reach a list inside another one.
- **A position, `items[0]`.** Another process may have moved the items since they were read.
- **A pipeline with `$map`.** It would allow the exact limit for `float`, but it rewrites the whole list, takes from 2.4
  to 3.2 times as long with 20 000 items, and every condition would have to be written again as an expression, with
  other rules for `null` and for types.
- **`each()` without conditions, for all the items.** It would be easy to add, but forgetting the condition would change
  everything, which is what `where()` avoids in an update. It can be added later with its own name.
- **Other names.** `item()` and `where_item()` suggest a single one.

## Typing

`each()` gives a reference that updates accept and queries do not: `where(Order.items.each(...).at(Item.n).eq(5))` is an
error for type checkers, because it has no `eq()`; the way to ask that is `matches()`. `FieldRef` becomes a kind of that
reference, so the signatures of `set()`, `inc()` and `unset()` keep accepting what they accept today.

A prototype of the signatures passes in Pyright, mypy and ty. The three accept the 11 correct calls, with lists,
optional ones, tuples, unions and two levels, and reject the 11 mistakes: a value of another type, conditions of another
model, a list of texts, a field that is not a list, no conditions, and using it in `where()`, among others.

## Performance

Changing one field of one item of about 60 bytes, in the middle of the list. Milliseconds, lowest and highest median of
the three versions, on this container and only indicative:

| Items | Read and `save()` | Only `arrayFilters` | `each()` | Pipeline with `$map` |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 2.2 – 2.8 | 1.0 | 1.1 – 1.2 | 1.0 – 1.1 |
| 1000 | 16.7 – 17.9 | 1.2 – 1.4 | 1.4 – 1.6 | 1.8 – 2.2 |
| 20 000 | 316 – 394 | 3.7 – 4.8 | 6.2 – 6.8 | 16.3 – 19.9 |

The difference between the two central columns is the condition in the filter, which goes through the list once more. It
is the price of knowing that the item was there, and only the updates that use `each()` pay it. An index over the
condition is used as with `matches()`.

Except for the first column, these are commands sent with PyMongo, without what Odeem adds to compile them. Compiling
the conditions of `matches()` takes from 6 to 9 µs. The implementation has to measure the rest, and show with
`benchmarks/run.py` that the other updates cost the same and compile to the same command.

## Compatibility

Nothing that works today changes. `UpdateCommand`, which `compile()` returns, gets one more field with the array
filters, empty by default.

## Out of scope

- `save()` sending only the items that changed. It compares two lists and cannot know which item is which.
- Items of a dict, and lists of texts or numbers.
- The exact limit for `float` and `Decimal`, and for the length of an inner list.
- Moving or sorting items.

## Order of the work

`set()`, `unset()` and `inc()` do not depend on anything that is not in `main`. The list methods inside an item come
after the code of [issue 83](https://github.com/UrielCuriel/odeem/issues/83), in a second pull request if it is not
merged by then.

## Questions

1. **The name, and that every matching item changes.** Recommended: `each()`, all of them.
2. **What happens when there is no item.** Recommended: the document does not match, `matched=0`.
3. **`limits="check"` only for `int`** in the first version. Recommended: yes, because it covers stock and counters, and
   is exact.

## Acceptance tests

On MongoDB 6, 7 and 8:

- Two processes that change different items: both changes are kept. The same with `Revision()`, and an outdated `save()`
  afterwards fails.
- The tables of this document, row by row, with `one()`, `many()`, `one_and_return()` and a transaction, checking what
  is stored. A document that does not match keeps its date and its revision.
- The items that change against those that `matches()` finds one by one, over random data and conditions.
- One, two and three levels, with several outer items that meet the condition and only some with the inner one.
- Unions, a base model with `Kind()`, BSON names, a list inside an embedded model that may be absent, a tuple, a list
  that may be `None`, and a collation.
- Several changes: same conditions, different ones, `1` against `True`, changing the field that is asked about, and a
  conflict in the same item in `one()` and `many()`.
- Every kind of validator of the table, and replacing the whole item with each.
- The limit, one before and one after, on both sides; a stored `null`, text, `NaN` or missing number; 300 simultaneous
  decrements; and the error for `float` and `Decimal`.
- Values that start with `$` or look like an operator. Errors name the model and the path, never the value.
- An upsert rejects it and sends nothing, also in an `upsert_many()` where the others are correct.
- The typing cases, in `research/p0/typing/cases/attr.py`.
- Updates without `each()` compile to the same command as before, and the cost with long lists.
