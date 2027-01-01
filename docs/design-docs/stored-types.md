---
title: Dates, durations, secrets and other types without a BSON type
description: "Storing date, timedelta, SecretStr, URLs, IP addresses, paths and dicts whose keys are not str"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: In Review
tags:
  - codec
  - models
---

# Dates, durations, secrets and other types without a BSON type

- Related: [#85](https://github.com/UrielCuriel/odeem/issues/85), and
  [#93](https://github.com/UrielCuriel/odeem/pull/93), which rejects these types when the class is defined.
- Evidence: Beanie 2.4.0, Pydantic 2.14.4 and MongoDB 8, and a throwaway prototype on `main` at 57dd58a. Neither is
  in the repository.

## Problem

```python
class Subscription(Model, collection="subscriptions"):
    id: Attr[Id]
    starts: Attr[date]
    trial: Attr[timedelta]
    token: Attr[SecretStr]
    callback: Attr[HttpUrl]
```

BSON has no type for any of these four fields, so Odeem rejects them. Beanie converts them when it stores them. An
application that comes from Beanie has to change the type of each one, and everything that uses it, before it can read
its own data.

## Goals

- The model keeps its types. What Beanie stored is read without a migration, and Beanie can read what Odeem stores,
  so both can run at the same time while an application moves.
- They can be used in filters, updates, sorting and indexes.
- A value is read back equal to what was stored, or storing it is an error.
- Models that do not use these types pay nothing.

## Proposal

### How each type is stored

| Type | Stored as | Order in MongoDB |
| --- | --- | --- |
| `date` | Date, at midnight UTC | By date |
| `timedelta` | Double, in seconds | By duration |
| `SecretStr`, `SecretBytes` | String or binary, **in plain** | Not useful |
| `AnyUrl` and its subclasses, such as `HttpUrl` | String, as Pydantic normalizes it | By text |
| `IPv4Address`, `IPv6Address`, and their networks and interfaces | String | By text, so `10.0.0.9` is after `10.0.0.10` |
| `PurePath` and its subclasses, such as `Path` | String | By text |
| `dict` with keys `int`, `UUID`, `ObjectId` or `date` | Document whose keys are `str(key)` | Not useful |

There is nothing to declare: the type of the field decides. They work wherever a type can be written: optional, in a
list, a set, a tuple or a dict, in an `Embedded`, in a contract, and as the identity of a model or of a `Ref`.

These are the formats of Beanie 2.4.0. Its older versions agree when they support the type: durations, secrets and
paths since at least 1.11, dates in 1.26 but not in 1.20, and URLs in 1.30 but not in 1.26. Before that, an application
had to choose its own format; see "Limits".

### The declared type decides, not the value

The conversion belongs to the field. A `date` inside `Any` or `dict[str, Any]` is still an error when it is stored: it
would come back as a `datetime`, and a `SecretStr` would come back as text that anyone can print.

For the same reason, a union is rejected when the class is defined if two of its members would be stored alike:

| Union | Beanie reads back |
| --- | --- |
| `date \| datetime` | A `date` as a `datetime` |
| `timedelta \| float` | A `timedelta` as a `float` |
| `HttpUrl \| str` | A URL as `str` |
| `SecretStr \| str` | Depends on the order of the union |

The groups are: dates; numbers; text, with `str`, enums and `Literal` of text; and binary. A union is only affected if
one of its members is in the first table. `date | None`, `date | str` and `IPv4Address | IPv6Address` are accepted,
because the stored value tells which one it is. So is a dict with one type of key, but not `dict[int | str, X]`, where
`1` and `"1"` would be the same key.

### Values that are not stored

| Value | Why it is an error |
| --- | --- |
| A `datetime` in a `date` field | Type checkers accept it, because it is a subclass, but its time would be lost |
| A `timedelta` that a double cannot hold | Its microseconds would change. It happens only beyond 200 years |

The error is `InvalidValueError`, and names the field and never the value.

### Reading

Pydantic already turns each stored value into the declared type, so reading has no conversion of its own:

- A stored date whose time is not midnight UTC is a validation error, as in Beanie. Cutting the time off would hide
  that the field has something else, or a day of another time zone.
- Durations stored as integers, and dates stored as `"2026-01-02"`, are read too. `save()` does not rewrite them unless
  the field changes.

### Queries and updates

An operand is converted like a stored value, by the type of the field:

```python
Subscription.find().where(Subscription.starts.gte(date(2026, 1, 1)) & Subscription.trial.lt(timedelta(days=30)))
# {"$and": [{"starts": {"$gte": datetime(2026, 1, 1, tzinfo=UTC)}}, {"trial": {"$lt": 2592000.0}}]}
```

- `eq()`, `in_()`, comparisons, `contains()`, `set()`, `asc()`, and `key()`, `min()` and `max()` of a `Group` work.
- `inc()`, `sum()` and `avg()` of a duration, and `trunc()` of a date, stay out. They can be added later.
- `page()` can sort by any of them except a secret, as it does with `Internal()`: the cursor contains the value.

### Secrets

**`SecretStr` hides a value in logs and JSON. It does not encrypt it, in Odeem or in Beanie.** The guide has to say it,
and also that:

- `compile()` shows the secret, because it returns what is sent to MongoDB.
- In JSON, a contract with the field gives `"**********"`. `Internal()` is still what keeps it out of contracts, and
  is recommended but not required.
- `odeem-filters` rejects a filter or an order on a secret: a client could guess it by asking.

### Other packages

`odeem-filters` accepts the other types in its JSON, as Pydantic reads them: `"2026-01-02"` for a date, `"P30D"` for a
duration. `odeem-migrations` works with raw documents and does not change.

## What stays rejected

| Type | What Beanie 2.4.0 does |
| --- | --- |
| `time`, `complex`, dataclasses, `PostgresDsn` and other addresses with several hosts | Fails when storing |
| `re.Pattern` | Stores it and cannot read it back |
| A `dict` whose keys are an enum that is not text | Fails when storing |
| A `dict` whose keys are `tuple` | Stores it and cannot read it back |
| `deque`, and a `dict` whose keys are `float`, `Decimal`, `bool` or `datetime` | **Stores and reads it** |

Only the last row can hold existing data. These types are unusual, and a key such as `"1.5"` contains a dot, which
MongoDB reads as a path. They can be accepted later without breaking anything.

## Alternatives

- **Keep rejecting them**, and let each application convert. Explicit, but every one of these fields changes its type,
  and `date` is too common for that.
- **Convert by the value**, as Beanie does. It is less code, but it loses the type inside `Any` and in unions, without
  an error.
- **A marker for each field**, such as `StoredAs("date")`. It makes the format visible, but there is one reasonable
  answer for each type, and it would be on every field.
- **Encoders registered by the application**, like `bson_encoders` in Beanie. An arbitrary function does not say how to
  read, compare or sort what it stores.
- **`date` as `"2026-01-02"`.** It has no time zone to misread, but it does not match existing data, and MongoDB has no
  date operations for text.
- **`timedelta` as integer milliseconds.** Exact at any length, but it loses microseconds and existing data would be
  read as seconds.
- **`SecretStr` only with `Internal()`.** Safer by default, but the model could not be moved as it is, and JSON already
  hides the value.

## Limits

- An application that set `bson_encoders` for one of these types has its own format. If Pydantic reads it, as with ISO
  dates in text, documents load, but **a filter does not find them**, because MongoDB compares by type. They need a
  [migration](migrations.md) first.
- A URL that something else stored without normalizing, such as `http://x.com` and not `http://x.com/`, is read, but
  `eq()` looks for the normalized one.
- Midnight UTC is not midnight for the user. A shell or a report in another time zone may show the day before.

## Performance

How to convert each field is resolved once per model, and fields of other types keep the function they have now. CPU
time per document with a list of 20 embedded models of 4 fields, 10th percentile of 60 rounds, best of two runs:

| Model | Encode | Read |
| --- | ---: | ---: |
| `datetime`, `float`, `str`, `str`: `main` | 28.4 µs | 12.2 µs |
| The same, with the prototype | 28.0 µs | 12.5 µs |
| `date`, `timedelta`, `HttpUrl`, `SecretStr`, with the prototype | 33.3 µs | 47.0 µs |

Models without these types cost the same. With them, encoding costs a little more. Reading costs more because
Pydantic builds the objects, and Odeem adds nothing to it. For each value:

| Type | Read by Pydantic | Encode |
| --- | ---: | ---: |
| `str` | 53 ns | 50 ns |
| `datetime` | 61 ns | 858 ns |
| `date` | 261 ns | 418 ns |
| `timedelta` | 271 ns | 443 ns |
| `SecretStr` | 198 ns | 34 ns |
| `HttpUrl` | 742 ns | 81 ns |
| `IPv4Address` | 1260 ns | 461 ns |
| `Path` | 576 ns | 48 ns |

They use the reading path that does not copy stored values. A subclass of one of these types written by the
application is decoded in full, because it may validate with any function.

## Compatibility

Nothing that can be stored today changes. The code goes on top of #93 and replaces its rejection of these types, and it
applies to [plain Pydantic models](https://github.com/UrielCuriel/odeem/pull/98) too. If #93 is published first, `date`
is rejected in one version and accepted in the next.

The prototype read a document that Beanie wrote with all of these types, inserted another one with the same stored
values, changed it, and Beanie read the result. 577 core tests pass on it, against a replica set and a standalone
server; those of the guide, the README and FastAPI were not run. It does not have the checks on unions, on identities
or on secrets.

## Questions for the reviewer

1. Should Odeem store these types as Beanie does, with nothing to declare? Recommended: yes. It is the only answer that
   is hard to change later.
2. Can a `SecretStr` be stored in plain without requiring `Internal()`? Recommended: yes, with the warning in the guide.
3. Does the application to migrate use `bson_encoders`, or a type of the last row of "What stays rejected"?
   Recommended: leave both out unless it does.

## Acceptance tests

- Each type alone, optional, in a list, a set, a tuple, a dict and an `Embedded`: insert, read, `save()`, `replace()`,
  `save_many()` and upsert, checking the BSON type that MongoDB stores.
- Documents with the values that Beanie stores are read, and a `save()` without changes writes nothing.
- A `date` as an identity, in a `Ref` and in a cursor of `page()`; each type of key in a dict.
- Every comparison, `contains()`, `set()` and `Group` on dates and durations, against MongoDB.
- Each union of the table fails when the class is defined and names the field; the accepted ones keep their type.
- `Any` with each type fails when it is stored.
- A `datetime` in a `date` field, assigned without validation or given to `eq()`; a duration of 300 years.
- A date with a time, an integer duration and a date in text, when reading.
- `page()` and `odeem-filters` reject a secret, and no error message contains one.
- The fast reading path and the complete one give the same entity.
- `benchmarks/run.py` before and after, in the pull request.
