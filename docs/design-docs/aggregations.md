---
title: Aggregations
description: Summarize documents inside MongoDB, with a typed and validated result
author: Claude, at Uriel's request
created: 2026-12-29
updated: 2026-12-31
status: Ready for Implementation
tags:
  - core
  - queries
  - P6
---

- Approved by Uriel (2026-12-31)

## 🎯 Objective

Count, add and group documents on the server, with the same typing, context and validation that `find()` already has.

---

## ✅ Goals

- Declare what is grouped and what is calculated, without field names as text.
- Let Pyright, mypy and ty check the result without a plugin.
- Fail when stored data does not match the model, instead of returning a result that leaves it out. The limits of this
  promise are in "What is checked".
- Run a pipeline written by hand without losing the typed filter, the active database or the transaction.
- Use less client CPU than Beanie for the same aggregation, and add no cost to the other operations.

## 🚫 Non-Goals

- Typing the whole MongoDB aggregation language (`$lookup`, `$facet`, windows, expressions).
- Writing to collections from a pipeline (`$out`, `$merge`).
- Resolving relations: `Ref` and `load_refs()` do that.
- Letting an external client decide what is grouped. That would extend `odeem-filters`, with a design of its own.

---

## 🧠 Background

Today this needs PyMongo directly. Three things are lost: checked names and types, validation of the result, and the
active transaction, because Odeem does not expose its session. The other option is to read the documents and add in
Python. With 1000 orders of 50 lines each, that took 124 ms, against 17 ms when grouping on the server.

[DESIGN.md](../DESIGN.md) plans it for P6, as explicit pipelines with a result model.

MongoDB also behaves in ways that raise no error and return wrong data:

- Adding a field that is inside a list gives 0.
- `$sum` and `$avg` skip what is not a number: adding 1, `"2"` and 3 gives 4. `$min` and `$max` compare values of
  different types, so the lowest of 1 and `"2"` is 1.
- One stored `double` turns a sum of integers into a `double`. Adding 2^60 + 1 and `0.0` loses the 1, and Pydantic
  accepts the rounded result as an `int`. A validated result does not prove that the operands were valid.
- When grouping by several fields, `null` and a missing key can form different groups.
- `$unwind` treats an object or a number as a list of one item.
- Unwinding a list (`$unwind`) repeats the fields of the document, so its total is added several times.

### Alternatives considered

| Alternative | For | Against |
| --- | --- | --- |
| **A class that declares the result** (proposed) | Typed without a plugin; reusable, and works as an API response | One class to declare per report |
| Chained methods: `.group_by(x).sum(y)` | Short for a one-off | The type of the row cannot be inferred without a plugin |
| One method per value: `.sum(Order.total)` | Very short | One round trip per value, and it does not group |
| Only pipelines by hand with a result model | Very little code to maintain | Names are text again, and the silent errors remain |

---

## 🧭 Overview

```mermaid
graph LR
    A["find().where()"] --> B{"How is it summarized?"}
    B -->|"group(Class)"| C[Generated and checked stages]
    B -->|"aggregate(stages, Model)"| D[Stages written by hand]
    C --> E[Active database and transaction]
    D --> E
    E --> F[Validated result]
```

---

## 🔑 Public API

### Groups

```python
class SalesByDay(Group[Order]):
    day: Attr[datetime] = Order.created_at.trunc("day", ZoneInfo("Europe/Madrid"))
    status: Attr[str] = Order.status.key()
    orders: Attr[int] = count()
    revenue: Attr[Decimal] = Order.total.sum()

rows = await (
    Order.find()
    .where(Order.total.gt(0))          # chooses documents
    .group(SalesByDay)
    .where(SalesByDay.orders.gt(10))   # chooses groups
    .sort(SalesByDay.day.desc())
    .to_list()                         # list[SalesByDay]
)
```

| Declaration | Result |
| --- | --- |
| `field.key()` | One group per value |
| `field.trunc("month", zone)` | One group per day, week, month, etc. |
| `count()` | How many documents there are |
| `field.sum()`, `field.avg()` | Sum and average of an `int`, a `float` or a `Decimal` |
| `field.min()`, `field.max()` | Lowest and highest value |

Without any key there is a single group with everything. If no document meets the filter, there are no groups.

### Items of a list

```python
class BySku(Group[Order], unwind=Order.lines):
    sku: Attr[str] = Order.lines.at(Line.sku).key()
    quantity: Attr[int] = Order.lines.at(Line.quantity).sum()
```

### Pipeline written by hand

```python
await Order.find().where(Order.status.eq("paid")).aggregate(stages, Report).to_list()
```

---

## ⚙️ Detailed design

### Invariants and contracts

- The declared type matches the calculation. The type checker verifies it, and it also fails when the class is defined.
- A field inside a list can only be used if that list is the one in `unwind=`.
- `null` and a missing key are always the same group, in every supported version of MongoDB.
- An `Internal()` field does not appear in a group unless `internal=True`, as in contracts.
- In a group, a user value never becomes an operator or a field path. A pipeline written by hand is outside this
  guarantee: see "Pipelines written by hand".
- A result field cannot be stored as `_id`, because MongoDB keeps the key of the group there, and two fields cannot
  share a name. Both fail when the class is defined, whether the name is the field's own, comes from `BsonName()` or
  is inherited.
- `trunc()` accepts only its listed units and a `ZoneInfo` with a name. Anything else fails when the class is defined.
- Compiling needs no connection. The database and the transaction are resolved when it runs.
- A model with `kind=` groups only its own documents. The base model of a collection follows
  [Unknown kinds in the base model](unknown-kinds.md): if the documents chosen by `find()`
  include one of an unknown kind, `group()` and `aggregate()` fail with `UnknownKindError`, with the same two steps as
  `count()`. `any_kind()` groups the whole collection.
- Text is compared as the collection does. See "Text and collation".

### What is checked

Grouping is strict, and there is no lenient mode. To leave documents out, filter them with `where()`, so that the code
shows it. An error names the group class, the field and the BSON type found, never the value.

These are the stored types that each field accepts. Nothing else is converted:

| Type in the model | Accepted in MongoDB |
| --- | --- |
| `int` | `int`, `long`. A `double` fails, even if it is 2.0 |
| `float` | `double`, `int`, `long`. A `decimal` fails, because it would turn the whole result into a `decimal` |
| `Decimal` | `decimal` only. An average of integers would be a `double` |
| Any other | The type that Odeem writes for it |

Only the BSON type is checked, not the other rules of the model, such as a range or the values of an `Enum`.

| Case | Behaviour |
| --- | --- |
| `sum()`, `avg()`, `min()`, `max()` or `trunc()` finds a type that is not accepted | Fails, even if its group is not returned |
| `key()` finds a type that is not accepted | It is a group of its own, and fails if that group is returned |
| `key()` finds equal numbers of different types, such as 2 and 2.0 | One group, as in MongoDB. Fails if it is returned and its key does not convert exactly |
| `null` or missing in a field that allows `null`, or with `nullable()` | Ignored; it is a group of its own in a key |
| `null` or missing in any other field | The same as a type that is not accepted, even if the model has a default |
| The total of an `int` does not fit in 64 bits | Fails if that total is returned, filtered or sorted by |
| The total of an `int` goes over 64 bits on the way, and comes back | Exact |
| The total of a `Decimal` needs more than 34 digits, at the end or on the way | Rounded by MongoDB, and cannot be detected. 10^40 + 1 - 10^40 gives 0 |
| `sum()` of a `float`, and any `avg()` | Approximate |
| `NaN` or infinity in a `float` | Follows MongoDB: `NaN` makes a sum `NaN`, and is the lowest value |
| `NaN` or infinity in a `Decimal` | Fails if it reaches the result, because Pydantic rejects it |

### When it is checked

`where()`, `sort()` and `limit()` after `group()` must not hide a wrong result, so each check runs where it cannot:

- **The values that are calculated with** are checked inside the `$group` stage, before any group is filtered. MongoDB
  stops at the first one that is not valid. There is no second query, so what is checked is what was added.
- **A filter on a key** is the exception. MongoDB applies it to the documents, before grouping, to use the index. The
  documents left out are in no returned group and are not checked, as if they had been left out with `find().where()`.
- **Sums of `int`** are checked right after grouping, before any filter or order that uses them. MongoDB turns a total
  that does not fit into a `double`, where 2^63 and 2^63 + 1 are the same number, so comparing it could choose the wrong
  group. A group left out for another reason does not have its total checked, because it decided nothing.
- **The type of keys** is checked on the groups that are returned, before converting them. Without this, Pydantic
  would turn a key `"2"` into 2, and there would be two rows for the same key.
- **A group left out by a filter or a limit does not have its key checked**, as `find()` does not check the documents it
  does not return. The other rows are still right: a key that is not equal never joins their group.

A check that fails is an error of the server, so inside a transaction MongoDB aborts it.

A row has exactly the fields that the class declares.

### Documents and items

With `unwind=` there is one row per item, and the fields of the document are repeated in all of them.

| With `unwind=` | Fields of the item | Fields of the document |
| --- | --- | --- |
| `key()`, `trunc()`, `min()`, `max()` | Allowed | Allowed: repeating a value does not change them |
| `sum()`, `avg()` | Allowed | Rejected when the class is defined: they would count once per item |
| `count()` | Counts items | — |

MongoDB treats a value that is not a list as a list of one item, so an old document with an object where the model has
a list would be counted with no error. The list is checked before it is unwound:

| Stored in the list field | Behaviour |
| --- | --- |
| An empty list | No items, so the document is in no group |
| `null` or missing, if the field allows `null` or with `nullable()` | The same as an empty list |
| `null` or missing in any other field | Fails, like the rest of the fields |
| An object, a text or a number | Fails |
| A list with an item of another type, such as a number or a list among objects | Fails, even with only `count()` |
| A list with a `null` item | Fails, unless the type of the item allows `null` |

- Counting documents per item needs distinct values, which are left for later.

### Text and collation

A collection can be created with a collation that ignores case or accents. Grouping follows it, as `find()` does:

- `"a"` and `"A"` are then one group, whose key is one of the two. Which one is not defined.
- `min()`, `max()` and `where()` use the same order. The highest of `"a"` and `"B"` is `"B"` there, and `"a"` without a
  collation.
- Odeem does not choose another collation for a group. `aggregate()` has no option for it either.

### No documents, and dates

- If no document meets the filter there are no rows, with or without keys: `one_or_none()` gives `None`, not zeros.
- A day starts at midnight in its time zone, so on the days when the clock changes it has 23 or 25 hours. The value is
  an instant in UTC.

### Pipelines written by hand

They are trusted Python code. They are not a way to filter external input or to authorize: the initial `where()` chooses
the first documents, but a later `$lookup` or `$unionWith` can read others.

A value that comes from outside must be placed where MongoDB cannot read it as an operator or a field path:

| Place | Unsafe | Safe |
| --- | --- | --- |
| Filter of the first documents | `{"$match": {"name": value}}` | `.where(User.name.eq(value))` |
| A later `$match` | `{"name": value}` | `{"name": {"$eq": value}}` |
| An expression | `{"$concat": ["$name", value]}` | `{"$concat": ["$name", {"$literal": value}]}` |
| Name of a field or an operator | Any external value | Choose it from a fixed list in the code |

Odeem cannot detect the unsafe form, because it looks the same as one written on purpose.

- The stages are copied when the query is built, and `compile()` returns another copy. Changing either does not change
  the query.
- `$out` and `$merge` are rejected when the query is built and again when it is compiled. MongoDB only allows them as
  stages of the main pipeline, so checking there is enough.
- `$changeStream` is rejected in the same way. It never ends, and as a list it comes back empty. PyMongo has `watch()`.
- Any other stage is left to MongoDB, which knows its own version and topology. Its error is not hidden or retried. For
  example, `$currentOp` does not run on a collection, `$collStats` and `$indexStats` do not run in a transaction, and
  `$geoNear` must be the first stage, so it does not work after `where()` or on a model with `Kind()`.
- Odeem does not check the operands. Only the result is validated, with the conversions of Pydantic.
- The result model decides about fields it does not declare: an Odeem model rejects them, and a `BaseModel` ignores them
  unless it has `extra="forbid"`.
- An entity read this way does not support `save()`: the stages may have changed it.

### Size and time

- The whole result is loaded in memory, as with `find().to_list()`. There is no hidden limit, which would lose groups
  without saying so: use `limit()`.
- On the server, a group larger than 100 MB of memory uses the disk, which is the default since MongoDB 6.
- `pymongo.timeout()` limits the time of an aggregation, as in any other operation. A limit for the whole context is
  studied in [issue 55](https://github.com/UrielCuriel/odeem/issues/55), and will apply to both ways.
- Reading groups one by one with `stream()` is left for later.

### Performance

Types are resolved once per class, not per row. Grouping adds nothing to current reads and writes. It is measured
against PyMongo with Pydantic and against Beanie, the references for the rest of the project.

The checks do cost time on the server. Median of 7 runs, adding one field of 200,000 documents in 50 groups:

| Query | MongoDB 6 | MongoDB 7 | MongoDB 8 |
| --- | ---: | ---: | ---: |
| Without checks | 105 ms | 101 ms | 32 ms |
| Checking the value inside `$group` (proposed) | 115 ms | 107 ms | 78 ms |
| Counting the values that are not valid | 116 ms | 116 ms | 83 ms |

Checking the list before unwinding it, with 40,000 documents of 5 items:

| Query | MongoDB 6 | MongoDB 7 | MongoDB 8 |
| --- | ---: | ---: | ---: |
| Without checking the list | 68 ms | 75 ms | 61 ms |
| Checking that it is a list | 74 ms | 81 ms | 66 ms |
| Checking also each item | 93 ms | 100 ms | 89 ms |

The items are only checked apart when nothing else would find a wrong one, as with only `count()`. If the group
calculates with a field of the item that cannot be `null`, that check already fails.

Checking the key inside `$group` too would find every wrong key, but MongoDB could no longer use its index:

| Query | Key not checked there (proposed) | Key checked there |
| --- | ---: | ---: |
| Only the key, with an index | 2 ms | 65 to 104 ms |
| `where()` on the key, with an index | 6 to 10 ms | 79 to 115 ms |

### Acceptance

- On generated data, with wrong types, `null`, missing keys, empty lists and large integers, every group either
  matches a calculation in Python or fails. Counts, keys, extremes, sums of `int` and sums of `Decimal` whose
  partial totals fit in 34 digits match exactly. Sums of `float` and averages match within a stated tolerance.
- A wrong value also fails when a sort, a limit or a filter on a calculated value leaves out its group.
- Each row of the table of lists, with only `count()` and with a field that allows `null`.
- Totals of `int` around 2^63, filtered, sorted and limited, and totals that go over and come back. Partial totals of
  `Decimal` over 34 digits, to confirm the documented limit.
- A collection whose collation ignores case, with keys, extremes and filters.
- The base model with a future kind, a missing kind and one of another type, and `any_kind()`.
- A result field stored as `_id` is rejected with one key, several keys and none, by alias and by inheritance.
- External values that look like operators or paths stay as text in the safe forms of the table.
- Dates around both clock changes of a year, in two time zones.
- Everything runs against real MongoDB 6, 7 and 8.

---

## 🧩 Proposed decisions

- **`unwind=` is explicit.** Unwinding a list as soon as one of its fields is used would be shorter, but it would
  multiply the totals of the document with nothing in the code to show it.
- **Strict, with no option to relax it.** A total that leaves documents out looks correct. The price is that one damaged
  document stops the report until it is migrated or filtered.
- **A wrong key is only found if its group is returned.** Finding all of them would cost the use of indexes, as the
  table above shows.
- **The default of the model is not applied.** `find()` does apply it to a missing field. Here it would hide data that
  was not migrated, and is impossible for values generated in Python, so it fails and says which field to migrate.
- **Adding a field of the document with `unwind=` is rejected**, with no option to allow it. The few cases that want it
  can use a pipeline.
- **Weeks start on Monday and the time zone is UTC** unless another is given. MongoDB starts them on Sunday.
- **It belongs in the core, not in a separate package.** It uses the fields, the context and the codec, and adds no
  dependencies.

### Settled in the review of 2026-12-29

- The result is declared as a class.
- Both ways go in, with the contracts above.
- Counting distinct values, the first or last value in some order, and `stream()` are left for later.

---

## 📌 Considerations

- `Order.address.at(Address.city)` looks like a `str` even if the address may be `null`. There must be a way to say so;
  I propose `nullable()`.
- `FieldRef` gains methods that only work inside a `Group`, and they appear in the autocompletion of every field.

---

## 🔗 Implementation references

- **[PR 37](https://github.com/UrielCuriel/odeem/pull/37)**: code written before this document. It is on hold and does
  not meet it yet: it does not check the operands, accepts rounded sums, allows adding fields of the document with
  `unwind=`, and a result field stored as `_id` replaces the key of the group. Without those checks it used 1.26 times
  the CPU of PyMongo with Pydantic, against 1.42 for Beanie.
- **[MongoDB: `$sum`](https://www.mongodb.com/docs/manual/reference/operator/aggregation/sum/)**: how it treats types.
