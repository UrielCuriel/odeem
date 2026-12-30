---
title: Aggregations
description: Summarize documents inside MongoDB, with a typed and validated result
author: Claude, at Uriel's request
created: 2026-12-29
updated: 2026-12-30
status: In Review
tags:
  - core
  - queries
  - P6
---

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
- A user value never becomes an operator or a field path.
- Compiling needs no connection. The database and the transaction are resolved when it runs.
- A model with `Kind()` groups only its own documents.

### What is checked

Grouping is strict, and there is no lenient mode. To leave documents out, filter them with `where()`, so that the code
shows it. An error names the group class and the field, never the value.

| Case | Behaviour |
| --- | --- |
| `sum()` or `avg()` finds something that is not a number | Fails |
| `min()` or `max()` finds a value of another type | Fails, even if that value is not the result |
| `key()` or `trunc()` finds a value of another type | Fails |
| `null` or missing in a field that allows `null`, or with `nullable()` | Ignored; it is a group of its own in a key |
| `null` or missing in any other field | Fails, even if the model has a default |
| `sum()` of an `int` does not fit in 64 bits, or a `double` was stored among them | Fails: the result is exact or there is none |
| `sum()` of a `Decimal` finds a `double` | Fails |
| `sum()` of a `Decimal` needs more than 34 digits | Rounded by MongoDB, and cannot be detected |
| `sum()` of a `float`, and any `avg()` | Approximate, as floating point is |
| `NaN` or infinity in a `float` | Follows MongoDB: `NaN` makes a sum `NaN`, and is the lowest value |
| `NaN` or infinity in a `Decimal` | Fails if it reaches the result, because Pydantic rejects it |

To check it, the same command also counts the operands that are not valid, and Odeem looks at the BSON type of each sum
before converting it. There is no second query, so what is checked is what was added.

### Documents and items

With `unwind=` there is one row per item, and the fields of the document are repeated in all of them.

| With `unwind=` | Fields of the item | Fields of the document |
| --- | --- | --- |
| `key()`, `trunc()`, `min()`, `max()` | Allowed | Allowed: repeating a value does not change them |
| `sum()`, `avg()` | Allowed | Rejected when the class is defined: they would count once per item |
| `count()` | Counts items | — |

- A document whose list is empty, `null` or missing has no items, so it is in no group.
- Counting documents per item needs distinct values, which are left for later.

### No documents, and dates

- If no document meets the filter there are no rows, with or without keys: `one_or_none()` gives `None`, not zeros.
- A day starts at midnight in its time zone, so on the days when the clock changes it has 23 or 25 hours. The value is an
  instant in UTC.

### Pipelines written by hand

- They are trusted Python code. They are not a way to filter external input or to authorize: the initial `where()`
  chooses the first documents, but a later `$lookup` or `$unionWith` can read others.
- The stages are copied when the query is built, and `compile()` returns another copy. Changing either does not change
  the query.
- `$out` and `$merge` are rejected when the query is built and again when it is compiled. MongoDB only allows them as
  stages of the main pipeline, so checking there is enough.
- Odeem does not check the operands. Only the result is validated.
- An entity read this way does not support `save()`: the stages may have changed it.

### Size and time

- The whole result is loaded in memory, as with `find().to_list()`. There is no hidden limit, which would lose groups
  without saying so: use `limit()`.
- On the server, a group larger than 100 MB of memory uses the disk, which is the default since MongoDB 6.
- `pymongo.timeout()` limits the time of an aggregation, as in any other operation.
- Reading groups one by one with `stream()` is left for later.

### Performance

Types are resolved once per class, not per row. Grouping adds nothing to current reads and writes. It is measured
against PyMongo with Pydantic and against Beanie, the references for the rest of the project.

The checks do cost time on the server. Median of 9 runs, grouping 200,000 documents with one sum and one average:

| Check of one field | MongoDB 6 | MongoDB 8 |
| --- | ---: | ---: |
| None | 114 ms | 39 ms |
| Is it a number? (`$isNumber`) | 118 ms | 49 ms |
| What is its type? (`$type`) | 124 ms | 90 ms |

So `int` and `float` use the first, together with the type of the result, which costs nothing. Only `Decimal` needs the
second.

### Acceptance

- On generated data, with wrong types, `null`, missing keys, empty lists and large integers, every group either matches a
  calculation in Python with exact numbers or fails.
- Dates around both clock changes of a year, in two time zones.
- Everything runs against real MongoDB 6, 7 and 8.

---

## 🧩 Proposed decisions

- **`unwind=` is explicit.** Unwinding a list as soon as one of its fields is used would be shorter, but it would
  multiply the totals of the document with nothing in the code to show it.
- **Strict, with no option to relax it.** A total that leaves documents out looks correct. The price is that one damaged
  document stops the report until it is migrated or filtered.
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

- **[PR 37](https://github.com/UrielCuriel/odeem/pull/37)**: code written before this document. It is on hold and does not
  meet it yet: it does not check the operands, accepts rounded sums and allows adding fields of the document with
  `unwind=`. Without those checks it used 1.26 times the CPU of PyMongo with Pydantic, against 1.42 for Beanie.
- **[MongoDB: `$sum`](https://www.mongodb.com/docs/manual/reference/operator/aggregation/sum/)**: how it treats types.
