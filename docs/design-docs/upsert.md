---
title: Upsert
description: Change a document, or create it if it does not exist, with a single write
author: Claude, for Uriel
created: 2026-12-29
updated: 2026-12-31
status: Implemented
tags:
  - writes
---

# Upsert

- Approved by Uriel (2026-12-31), `upsert_many()` included
- Evidence: `packages/odeem/tests/test_upsert.py`, against MongoDB 6, 7 and 8

## 🎯 Objective

Change the document that has a unique key, or create it if it does not exist, without reading first and without
duplicates even when several processes do it at once.

---

## ✅ Goals

- One atomic write per document, also when it creates.
- The created document is complete and valid, as with `insert()`.
- Two processes that create the same key at once end up with one document, provided that the unique index exists in that
  database.
- "Get or create" without touching the document that already exists.
- Many upserts in one request, for imports and synchronisation.
- Cost less than Beanie when creating, and no more than 25 % of CPU over PyMongo with Pydantic for a single operation.

## 🚫 Non-Goals

- Upserts by conditions that do not identify one document, such as ranges or `in_()`.
- Creating the unique index: Odeem inspects it, and does not create it when writing.
- Changing `save()` and `replace()`, which never create documents ([design](saving-and-revision.md)).
- Choosing between old and new values per document with a server expression, within one request.

---

## 🧠 Background

Today it has to be written by hand: try the change, insert if there was nothing, and repeat if another process got there
first. It is common in imports, counters, preferences and sign-ups by email.

MongoDB has `upsert=True`, with three traps:

- With a partial change it creates an incomplete document, which the model can no longer read.
- Without a unique index, two simultaneous upserts create two documents, with no error.
- It does not allow setting and incrementing the same field in one write.

### Alternatives considered

| Alternative | Why not |
| --- | --- |
| An `upsert=True` parameter in `update()` | It creates incomplete documents |
| Change and, if there was nothing, insert (Beanie) | Two commands when creating, and another process can write between them |
| Read and decide in the client | The race is the same, with one more read |
| Warn when the index is missing, instead of requiring it | Duplicates appear under load, when it is too late |

---

## 🧭 Overview

The user writes a normal update and adds the document to create when there is none:

```python
upsert = (
    User.update()
    .where(User.email.eq(email))
    .set(User.name, name)
    .inc(User.logins, 1)
    .or_insert(UserCreate(email=email, name=name))
)

result = await upsert.one()                   # result.inserted
user = await upsert.one_and_return("after")   # there is always an entity
```

```mermaid
flowchart TD
    A[where + changes + creation] --> B{Does where identify<br/>a single document?}
    B -- No --> E[Error, nothing is sent]
    B -- Yes --> C{Does the creation fit<br/>where and the changes?}
    C -- No --> E
    C -- Yes --> D[One atomic command]
    D --> F{Does it exist?}
    F -- Yes --> G[The changes are applied]
    F -- No --> H[It is created, with the changes on top]
```

---

## ⚙️ Detailed design

### How the creation and the change combine

The changes always apply. When creating, they go on top of the creation document:

| | It exists | It does not exist |
| --- | --- | --- |
| `set(field, v)` | `v` | `v`, even if the creation says otherwise |
| `inc(field, n)` | adds `n` | the creation value plus `n` |
| `unset(field)` | removed | not stored |
| Rest of the creation | untouched | stored |
| Creation date | untouched | now |
| Update date | now | now |
| Revision | goes up by 1 | 1 |

Without changes it is "get or create": if the document exists nothing is modified, not even the date or the revision.

### Counters that do not start at 0

Some start elsewhere on purpose, such as invoice numbers from 1000:

```python
invoice = await (
    Counter.update()
    .where(Counter.id.eq("invoices"))
    .inc(Counter.last, 1)
    .or_insert(CounterCreate(id="invoices", last=1000))
    .one_and_return("after")
)   # 1001 the first time, then 1002
```

MongoDB's `$inc` always starts from 0 when it creates. In this case the update is therefore sent as an aggregation
pipeline, which the server also applies atomically: if the document is new it starts from the creation, and then the
changes are applied. When the creation value is 0, or there is no `inc()`, the normal operators are used.

**How the server recognises a new document.** It must be exact, because a stored document is never completed or replaced:

- **`where()` has the identity**, alone or with other fields: the filter also asks for a reserved field to be `null`. A
  document without it matches, and MongoDB only writes that `null` when it creates. The document is new if it holds that
  `null` and nothing else but the fields of `where()`. The pipeline then replaces it with the creation.
- **`where()` only has another unique key:** a new document does not have `_id` yet, and a stored one always does.

So a stored document that only has its identity is not taken as new: the counter starts from 0 in it, as in `update()`, and
its other fields are not touched.

**The reserved field.** A model cannot declare it, neither as a name nor as an alias. The raw driver could still have
stored it, so no document is assumed to lack it. Checked on MongoDB 6 and 8:

| Stored in the reserved field | What the upsert does |
| --- | --- |
| Nothing | Changes the document |
| `null`, with any field that `where()` does not name | Changes the document and keeps the `null`, like any unknown field |
| Another value | `DuplicateKeyError`, and nothing is written |
| `null`, and nothing else but the fields of `where()` | Takes it as new: it cannot be told apart. Only that `null` is lost |

**How values stay as data.** The creation travels whole inside one `$literal`, and so does each value of `set()`. A text such
as `"$name"`, or a dictionary with keys that look like operators, is stored as it is. The only expressions are written by
Odeem, with paths that come from the model.

**Where a pipeline behaves differently** from the normal operators, Odeem makes it fail like them: adding to `null`, which
would leave `null`, and changing a field inside an embedded model that is `null`, which would replace it. The same goes for
adding to a date, and for a sum over 64 bits, which would become a float. The error names the model and the fields. One
difference remains: removing a field inside what is stored as a list is an error, and the normal operators ignore it.

### With the conditions of partial updates

[Partial updates](partial-updates.md) add conditions to the filter: that `inc()` stays within the limits of the field, and
that an embedded model exists. An upsert cannot carry them.
A document that exists and fails one would not be found, so MongoDB would try to insert it, and the limit is written with
`$expr`, which MongoDB does not accept in the filter of an upsert (checked on 6 and 8).

An upsert follows the same rules with one difference: whatever needs a condition is an error when it compiles. So a document that exists is never taken as missing, and no refusal can look like a duplicate key.

| In an upsert | Result |
| --- | --- |
| `inc()` that cannot leave the limits | Allowed |
| `inc()` towards a limit without `limits=`, and any `limits="check"` | Error when it compiles |
| `inc()` towards a limit, with `limits="ignore"` | Allowed: only the operand is checked if the document exists |
| A change inside an embedded model that may be absent and would be left incomplete | Error when it compiles: set it whole |
| Get or create, without changes | Allowed: there is nothing to check |

The rule looks at the model and the changes, so it is the same with normal operators, with a pipeline and in
`upsert_many()`, where one such upsert stops the whole request before sending. Whoever needs the limit creates the document
first, without changes, and then uses `update()` with `limits="check"`: two commands, each of them atomic.

### Many at once

```python
result = await User.upsert_many([upsert_1, upsert_2])   # matched, modified, and which positions were inserted
```

It fails like `insert_many()`: it checks everything before sending, tries them all, and `PartialWriteError` says which
ones were rejected.

### Invariants and contracts

- `where()` only compares with `eq()`, and covers the identity or every field of a unique index declared in the model.
- The creation has the same values as `where()` in those fields, and the changes do not modify them. Otherwise each call
  would create another document.
- Two different values for one field in `where()` are an error, and are not reduced to the last one.
- The index covers every document and compares exactly: partial, sparse, with a collation or over a list, it does not
  count. The exception is in the considerations below.
- An incomplete document is never stored: a change inside an embedded model that the creation lacks is an error.
- `inc()` never loses the creation value: a counter created at 1000 and incremented by 1 is stored as 1001. If the document
  exists and lacks the field, it counts from 0, as in a normal `update()`. If it holds `null`, there is an error.
- The document that would be created is validated with the changes applied: a creation value plus `inc()` that breaks a
  constraint is an error. When the document exists, what the table above says applies.
- All the errors above happen before sending, and name the model and the field, never the value.
- If another process creates the document just before, the call changes it instead of failing. Inside a transaction that
  is not possible, because MongoDB aborts it, and the duplicate key error is raised.
- A duplicate key is tried again once, and never more. If another process created the document, it is there now. If the
  duplicate is in another unique index, the same error comes back, and nothing was written. The error itself does not tell
  them apart: MongoDB names one index, and a document created just before may repeat several.
- If the connection drops, the driver's error is raised and it is not known whether the change was applied. Odeem does not
  repeat it, because `inc()` could count twice.
- `one_and_return()` reads the document after writing it. If a stored document does not fit the model, the validation error
  says that the change was written, so that nobody repeats it. `one()` does not read it.
- A change inside an embedded model that could leave it incomplete, in a document that exists, is an error when it compiles.
- If the key belongs to a document of another type in the same collection, there is an error: it is neither changed nor
  converted.
- All the upserts of one request use the same key, such as the email, and two with the same value are rejected: the result
  would depend on the order. The values of the key are compared, not the whole `where()`. Mixing keys is an error, because
  two of them could reach the same document without it being noticed.

---

## 🧩 Decisions

1. **Require a declared unique index.** It prevents duplicates. In exchange, whoever has the index only in MongoDB must
   declare it in the model. Odeem checks the declaration, not that the index exists: checking it on each write would cost
   another command. **Without the index in the database there can be duplicates**, so `inspect_indexes()` should run on
   each deployment.
   Relaxing it later is compatible; tightening it is not.
2. **The changes win over the creation.** It fits in one atomic command. The alternative, creating the document as given
   and not applying the changes, needs two commands.
3. **`inc()` starts from the creation value.** Agreed with Uriel (2026-12-29). The first document of a counter that starts at
   1000 is 1001, because the changes always apply, also when creating. Whoever wants the first one to be 1000 starts at 999.
4. **`or_insert()` as part of `update()`**, not a separate `upsert()`: it reuses `where()`, `set()` and `inc()`, and makes
   the user give the complete document.
5. **Include `upsert_many()` from the start.** Imports are the main use, and one by one costs about 20 times more.

---

## 📈 Performance

Medians against MongoDB 8 on the same machine, with a document of eight fields and a contract to create it:

| | PyMongo + Pydantic | Odeem | Beanie 2.4.0 |
| --- | --- | --- | --- |
| One that exists, CPU / total in ms | 0.39 / 1.20 | 0.50 / 1.38 | 0.42 / 1.24 |
| One that is created, CPU / total in ms | 0.37 / 1.16 | 0.51 / 1.43 | 0.94 / 2.00 |
| 1000 together that exist, CPU / total in ms | 11 / 47 | 50 / 84 | not offered |
| 1000 together that are created, CPU / total in ms | 12 / 53 | 50 / 91 | not offered |

- **The goal for one operation, 25 % of CPU over PyMongo, is not met by a little.** Repeated runs gave from 24 to 30 %, in
  the worst moments 36 %. It is about 0.1 ms per call: building the entity from the contract, compiling, and entering the
  context. `insert()` spends about 15 %.
- A counter that does not start at 0 takes 0.41 ms of CPU, against 0.29 with a pipeline written by hand that checks nothing.
  Only those counters pay it.
- Reads and the other writes are not touched.

---

## 🧪 Acceptance tests

- Each row of the two tables above, on MongoDB 6, 7 and 8, checking what is stored and not only the result.
- A valid document at its limit: the upsert that would leave it is rejected when it compiles, and nothing changes.
- Concurrent increments from a non-zero start: one document, and consecutive numbers.
- Get or create over a document at its limit, and over one without its optional embedded model: neither changes.
- The same upsert alone and in `upsert_many()` gives the same document or the same error.
- Two processes that create the same key at once, and a duplicate in another unique index.

---

## 📌 Considerations

- The creation is validated on every call, even if the document already exists.
- Partial unique indexes do not work, because they do not cover every document. The exception is those of a model that
  shares its collection, which cover all of its own ([inheritance](inheritance.md)).
- `upsert_many` would become a reserved name in models.
- It has not been tried on a sharded cluster, where MongoDB asks for the shard key in the filter.

---

## 🔗 References

- [Bulk writes](bulk-writes.md): `insert_many()`, `save_many()` and `PartialWriteError`.
- [MongoDB: upsert and unique indexes](https://www.mongodb.com/docs/manual/reference/method/db.collection.updateOne/)
