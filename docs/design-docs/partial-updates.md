---
title: Partial updates that keep the document valid
description: "What an increment, a write inside an embedded model and save() guarantee about the stored value"
author: Claude, for Uriel
created: 2026-12-30
updated: 2026-12-31
status: Implemented
tags:
  - writes
---

# Partial updates that keep the document valid

- Approved by Uriel (2026-12-31), with the recommended answers
- Evidence: `packages/odeem/tests/test_partial_updates.py`, against a real MongoDB

## Problem

`update()` and `save()` send changes, not documents, so they cannot validate the result. Odeem already rejects a partial
update that would skip a `@model_validator` or a `@field_validator`. Three cases remain, all reproduced with MongoDB 8:

| Write | What is stored |
| --- | --- |
| `inc(Account.balance, -5)`, with `balance` at 3 and `ge=0` | `balance: -2` |
| `set(User.address.at(Address.city), "Rome")`, in a document without `address` | An `address` without its other required fields |
| Two `save()` calls, one raising `low` and the other lowering `high`, with an `AfterValidator` on the embedded field that holds both | `low: 8, high: 2` |

None of them fails. The error comes later and somewhere else: the document cannot be read, and neither can any list that
includes it. `inc()` says in its docstring that it does not check constraints, but nothing warns whoever uses it.

## Guarantee

An update that Odeem accepts does not make a valid document unreadable, unless the call says that it takes that risk.

It assumes that the document was valid before. It says nothing about writes from the raw driver. An update that cannot
be applied either does not match or raises the error of MongoDB; in both cases nothing is written.

## Proposal

### Increments

What matters is whether the increment can leave the limits of the field:

| Field and increment | Behaviour |
| --- | --- |
| No constraints, or limits on the other side: `ge=0` with `inc(views, 1)` | As before |
| A limit on the other side that zero plus the increment does not meet, if the field may be missing: `ge=5` with `inc(credit, 1)` | Error when it compiles, unless `limits=` is given |
| A limit on that side: `ge=0` with `inc(balance, -5)` | Error when it compiles, unless `limits=` is given |
| Any other rule about the value: `multiple_of`, a validator | Error when it compiles, unless `limits="ignore"` is given |

```python
Account.update().where(Account.id.eq("ada")).inc(Account.balance, -5, limits="check")
```

- `limits="check"` adds the condition to the filter, so MongoDB checks and writes in one atomic step. A document that
  would leave the limits does not match, like any other that does not meet `where()`: `one()` returns `matched=0`, and
  `many()` skips it.
- `limits="ignore"` is what happens today, but in writing.
- The condition is about the exact sum that MongoDB would store, so the server calculates it with `$add`. Comparing with
  the limit minus the increment is not the same in binary floating point: they disagreed in 17 of 200 000 random cases.
  `$add` and `$inc` gave the same value and type in 150 pairs of `int`, `long`, `double` and `Decimal128`, including
  promotions, infinity and `NaN`. The exception is a sum over 64 bits, where `$inc` fails and writes nothing.
- The sum must also be finite if the field requires it: a `Decimal`, unless it allows infinity, or a `float` with
  `allow_inf_nan=False`. Their overflow gives infinity in MongoDB, which such a field cannot read. It needs an extreme
  value, so it is only checked when `"check"` is used, and is listed under [limits](#limits) otherwise.
- With `"check"`, a document without the field does not match, because the increment would become its value.

The choice is explicit because `matched=0` gets a second meaning, "it would leave the limits", and whoever writes the
code has to know it.

### Writes inside an embedded model

If the embedded model may be absent, and the update does not give all of its required fields, Odeem adds the condition
that it is stored as an object. The document without it does not match, instead of getting half an embedded model. This is
what happens with each stored value, checked in MongoDB 8:

| Stored in `address` | Today | With the condition |
| --- | --- | --- |
| An object | Written | Written |
| Nothing | Half an embedded model | Does not match |
| `null`, a text or an empty list | Error of MongoDB | Does not match |
| A list of objects | Error of MongoDB | Error of MongoDB |

The condition and the write are one atomic step, so removing `address` at the same time cannot get in between.

- `save()` already does this. An update inside a union does too, through its discriminator.
- If every field of the embedded model that the update leaves out has a default, nothing changes: creating it is correct,
  and it is a common way to store preferences. Those fields are read like any other that is missing: Pydantic does not
  validate a default, and a `default_factory` runs on each read. An embedded model with a validator, of its own or in
  its field, does not get here, because the update is already rejected.
- It applies at every level, also for `inc()`. `unset()` creates nothing and does not need it.

### `save()` with a validator on an embedded field

`save()` compares an embedded model field by field, so two processes can write one half each. If the field has a
validator and the model has no `Revision()`, `save()` writes the embedded model whole:

- What is stored is always a value that was validated. In exchange, if two processes change different fields of that
  embedded model, the last one wins and the change of the first is lost without an error. Today both are kept. The guide
  will say so, and that `Revision()` avoids it.
- A validator counts wherever it is: around the embedded model, or around another one that contains it. The outermost one
  that has it is written whole. The rest of the document is still compared field by field.
- Unknown fields inside make it fail with `UnknownFieldsError`, as in a list.
- With `Revision()` nothing changes: the second `save()` already fails.

### Upserts

In an [upsert](https://github.com/UrielCuriel/odeem/pull/40) these conditions cannot go in the filter. If the document
exists but would leave the limits, MongoDB would not find it and would try to insert it, which ends in
`DuplicateKeyError`. MongoDB does not accept `$expr` in the filter of an upsert either. So an upsert
rejects `limits="check"`, and a write that needs the condition on an embedded model, until its own design says how to
tell the two cases apart.

## Alternatives

- **Adding the limit to every increment without asking.** Shorter, but a `matched=0` that used to mean "it does not
  exist" would change its meaning in existing code.
- **Rejecting without offering `"check"`.** Everyone would write `where(Account.balance.gte(5))` by hand. It works today,
  but the number has to be kept in step with the increment and the limit.
- **An update with an aggregation pipeline that fails when the limit is exceeded.** It would tell the two reasons for
  `matched=0` apart, but the error of MongoDB is generic, and it changes how all the operators of the update are written.
- **A `$jsonSchema` validator in the collection.** It also covers the raw driver, but Odeem does not change collections by
  itself, and it cannot express Python validators. Whoever wants one can add it.
- **Requiring `Revision()` for a validator on an embedded field**, as for `@model_validator`. Consistent, but models that
  work today would stop saving. Writing the value whole keeps it correct without asking for anything.

## Limits

- An increment that does not fit in 64 bits, or over `null`, is already an error of MongoDB, and nothing is written.
- A `Decimal` without `limits="check"` that goes over 10^6144 is stored as infinity and cannot be read.
- `inc()` on a document without the field starts from zero and not from the default of the model. With `default(10)`, a
  document that lacks it reads as 10, and after `inc(1)` as 1. This design only prevents it if 1 is not valid, and the
  guide says so.

## Performance

Which case applies depends on the field, so it is resolved once per model. Fields without limits, and embedded models
that are required or complete, compile to the same command as today.

An extra condition has a cost, because MongoDB has a faster path for a filter with only `_id`. Measured in MongoDB 8 on
this container, median of 15 rounds of 200 updates, so only indicative:

| Filter | Time per update |
| --- | ---: |
| Only `_id` | 608 µs |
| With a limit | 765 µs |
| With an embedded model that must exist | 721 µs |

Only the updates that need the condition pay for it. The implementation has to show, with `benchmarks/run.py`, that the
rest do not.

## Compatibility

**Breaking:** an `inc()` towards a limit stops compiling until it has `limits=`. The error says which two values it
takes. The other two changes need nothing from existing code, but an update inside an absent embedded model starts
returning `matched=0`, and a `save()` can raise `UnknownFieldsError` where it did not.

## Questions answered

1. An increment towards a limit is an error until the call says what to do.
2. The two values are `limits="check"` and `limits="ignore"`.
3. `save()` writes the embedded model whole when its field has a validator and there is no `Revision()`.

## Acceptance tests

- Limits on each side, open and closed, with `int`, `float` and `Decimal`, one step before and after; a missing field,
  `null`, `NaN`, infinity and overflow. What MongoDB stores is compared with what Pydantic accepts, over generated pairs.
- 50 concurrent decrements over a balance that only allows 20: exactly 20 match, and it ends at the limit.
- `one()`, `many()`, `one_and_return()` and a transaction, checking what is stored and not only the result.
- Each stored value of the table above, at two levels, with BSON names, with and without defaults, in a base model with
  `Kind()`, and with another process removing the embedded model.
- The `save()` of the first table, with and without `Revision()`, with unknown fields, with the validator in an outer
  model, and a second `save()` of the same entity.
- An upsert rejects both conditions when it compiles.
- Updates that are not affected compile to the same command as before.
