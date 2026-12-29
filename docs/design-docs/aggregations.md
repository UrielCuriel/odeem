---
title: Aggregations
description: Summarize documents inside MongoDB, with a typed and validated result
author: Claude, at Uriel's request
created: 2026-12-29
updated: 2026-12-29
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
- Fail when MongoDB would give a wrong result without telling anyone.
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
- A `null` that the type does not allow, or a sum that does not fit in 64 bits, fails. An approximate value is never
  returned.
- An `Internal()` field does not appear in a group unless `internal=True`, as in contracts.
- A user value never becomes an operator or a field path.
- Compiling needs no connection. The database and the transaction are resolved when it runs.
- A model with `Kind()` groups only its own documents.
- An entity read with a pipeline does not support `save()`: the stages may have changed it.
- In a pipeline written by hand, Odeem does not check the stages. It does reject `$out` and `$merge`.

### Performance

Types are resolved once per class, not per row. Grouping adds nothing to current reads and writes. It is measured
against PyMongo with Pydantic and against Beanie, the references for the rest of the project.

---

## 🧩 Proposed decisions

- **`unwind=` is explicit.** Unwinding a list as soon as one of its fields is used would be shorter, but it would
  multiply the totals of the document with nothing in the code to show it.
- **What is stored is what is grouped.** If a document lacks a field, it counts as `null`, even if the model has a
  default. `find()` does apply the default, so the two can differ. Applying it here too would hide data that was not
  migrated, and is impossible for values generated in Python.
- **Weeks start on Monday and the time zone is UTC** unless another is given. MongoDB starts them on Sunday.
- **It belongs in the core, not in a separate package.** It uses the fields, the context and the codec, and adds no
  dependencies.

### Questions for Uriel

1. **Is the result declared as a class?** This decision settles the rest. I propose yes, for the typing.
2. **Do both ways go in, or only one?** I propose both: groups cover the usual cases, and pipelines avoid having to
   extend the builder for each new one.
3. **Is a calculation that you often use missing?** Counting distinct values, collecting values in a list, and the
   first or last one in some order are left out. They can be added later without breaking anything.

---

## 📌 Considerations

- `Order.address.at(Address.city)` looks like a `str` even if the address may be `null`. There must be a way to say so;
  I propose `nullable()`.
- The whole result is loaded in memory. There is no `stream()`.
- `FieldRef` gains methods that only work inside a `Group`, and they appear in the autocompletion of every field.

---

## 🔗 Implementation references

- **[PR 37](https://github.com/UrielCuriel/odeem/pull/37)**: code written before this document. It is on hold, and will
  change or be closed according to what is approved here. The measurements come from it: 1.26 times the CPU of PyMongo
  with Pydantic, against 1.42 for Beanie.
