---
title: Partial updates that keep the document valid
description: "What an increment, a write inside an embedded model and save() guarantee about the stored value"
author: Claude, for Uriel
created: 2026-12-30
updated: 2026-12-30
status: In Review
tags:
  - writes
---

# Partial updates that keep the document valid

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

It assumes that the document was valid before. It says nothing about writes from the raw driver.

## Proposal

### Increments

What matters is whether the increment can leave the limits of the field:

| Field and increment | Behaviour |
| --- | --- |
| No constraints, or limits on the other side: `ge=0` with `inc(views, 1)` | As today |
| A limit on that side: `ge=0` with `inc(balance, -5)` | Error when it compiles, unless `limits=` is given |
| Any other rule about the value: `multiple_of`, a validator | Error when it compiles, unless `limits="ignore"` is given |

```python
Account.update().where(Account.id.eq("ada")).inc(Account.balance, -5, limits="check")
```

- `limits="check"` adds the condition to the filter, so MongoDB checks and writes in one atomic step. A document that
  would leave the limits does not match, like any other that does not meet `where()`: `one()` returns `matched=0`, and
  `many()` skips it.
- `limits="ignore"` is what happens today, but in writing.
- The condition is about the exact sum that MongoDB would store. For decimals in binary floating point, comparing with
  the limit minus the increment is not the same: they disagreed in 17 of 200 000 random cases.
- With `"check"`, a document without the field does not match, because the increment would become its value.

The choice is explicit because `matched=0` gets a second meaning, "it would leave the limits", and whoever writes the
code has to know it.

### Writes inside an embedded model

If the embedded model may be absent, and the update does not give all of its required fields, Odeem adds the condition
that it exists. The document without it does not match, instead of getting half an embedded model.

- `save()` already does this. An update inside a union does too, through its discriminator.
- If every field of the embedded model that the update leaves out has a default, nothing changes: creating it is correct,
  and it is a common way to store preferences.
- It applies at every level, also for `inc()`. `unset()` creates nothing and does not need it.

### `save()` with a validator on an embedded field

`save()` compares an embedded model field by field, so two processes can write one half each. If the field has a
validator and the model has no `Revision()`, `save()` writes the embedded model whole:

- What is stored is always a value that was validated. If two processes change it, the last one wins.
- Unknown fields inside make it fail with `UnknownFieldsError`, as in a list.
- With `Revision()` nothing changes: the second `save()` already fails.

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
- `inc()` on a document without the field starts from zero and not from the default of the model. With `default(10)`, a
  document that lacks it reads as 10, and after `inc(1)` as 1. It is valid, so this design does not change it, and the
  guide will say so.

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

## Questions for the reviewer

1. Should an increment towards a limit be an error until the call says what to do? Recommended: yes. The project is in
   alpha, and it is the only one of the three where Odeem cannot choose without changing what `matched` means.
2. Are `limits="check"` and `limits="ignore"` good names? Recommended: yes.
3. Should `save()` write the embedded model whole when its field has a validator and there is no `Revision()`?
   Recommended: yes, rather than requiring the revision.

## Acceptance tests

- Limits on each side, open and closed, with `int`, `float` and `Decimal`; a missing field and `null`.
- 50 concurrent decrements over a balance that only allows 20: exactly 20 match, and it ends at the limit.
- `one()`, `many()`, `one_and_return()` and a transaction, checking what is stored and not only the result.
- An absent embedded model, `null` and present, at two levels, with and without defaults, and in a base model with
  `Kind()`.
- The `save()` of the table, with and without `Revision()`, and with unknown fields.
- Updates that are not affected compile to the same command as before.
