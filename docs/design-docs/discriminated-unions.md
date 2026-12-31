---
title: Discriminated unions of embedded models
description: "Fields that contain one of several embedded models"
author: Claude, for Uriel
created: 2026-12-28
updated: 2026-12-29
status: Implemented
tags:
  - metadata
---

# Discriminated unions of embedded models

- Approved by Uriel (2026-12-29)
- Evidence: `packages/odeem/tests/test_unions.py`, against MongoDB 8, and case S08 of `research/p0/typing/cases/attr.py`

## Decision

A field can contain one of several embedded models, if one of their fields says which:

```python
class Card(Embedded):
    kind: Attr[Literal["card"]] = default("card")
    last4: Attr[str]

class Transfer(Embedded):
    kind: Attr[Literal["transfer"]] = default("transfer")
    iban: Attr[str]

type Method = Annotated[Card | Transfer, Field(discriminator="kind")]

class Order(Model):
    id: Attr[Annotated[Id, Generated()]]
    payment: Attr[Method]
    attempts: Attr[list[Method]]

Order.find().where(Order.payment.at(Card.last4).eq("4242"))
```

- It is Pydantic's discriminated union, with nothing of Odeem's own. The discriminator is a normal field that is stored in
  MongoDB, with a text or integer `Literal` in each variant and the same BSON name in all of them.
- A union without a discriminator is rejected when the class is defined. Guessing from the shape of the document can
  silently choose wrong.
- `at()` receives a field of the variant. Pyright, mypy and ty check that it belongs to the union.
- `metadata()` describes it in `FieldMeta.variants`; `embedded` is still the embedded model when there is only one.
- Reading a document with an unknown discriminator fails. It is not left out.

**Querying adds no conditions; writing does.** `at(Card.last4)` is a path, `payment.last4`, and it compiles to that.
`update().set(Order.payment.at(Card.last4), ...)`, however, adds to the filter that the stored payment is a `Card`. Without
it, `last4` would be written inside a transfer, and the document could no longer be read.

**`save()`** compares field by field if the variant is the same, and requires that it still is in MongoDB. If the variant
changed, it writes the whole embedded model.

**Contracts.** A contract repeats the union, with the variants or with a contract per variant, and also needs the
discriminator. MongoDB receives the paths of all of them, and Odeem removes from each element what its contract does not
ask for.

**What a condition means.** `at()` always names a path, also in a union:

| Question | How to ask it |
| --- | --- |
| Which orders have this value in `payment.last4`? | `Order.payment.at(Card.last4).eq("4242")` |
| Which ones were paid by card? | `Order.payment.at(Card.kind).eq("card")` |
| Both | the two conditions in `where()` |
| Which ones have one attempt that meets two conditions? | `matches()`: see [Conditions on one embedded value](conditions-on-one-item.md) |

Two variants can use the same path. If they store different types, MongoDB compares only values of the type asked for, but
`ne()` also matches the other variant. In a list, each condition of `where()` can be met by a different item.

## Limits

- An update cannot write inside a variant that is in a list or a dict. MongoDB rejects some of those writes and silently
  ignores others, so Odeem rejects all of them.
- An update cannot write inside a union whose `Annotated` has a validator, because it would not run. The same goes for a
  single embedded model.
- `page()` does not sort by a field inside a union: another variant may store another type there, and MongoDB would skip
  it.
- `at()` goes into an embedded model and into a list of them. A dict or a list of lists can hold a union too, but no path
  of MongoDB reaches it, so `at()` rejects it. The same goes for a type that mixes both, such as `Card | dict[str, Card]`: the
  path would find only some of the documents.
- A discriminator stored in an array, such as `["card"]`, is of no variant. MongoDB would match it with `$eq`, so the
  condition that an update adds also rejects arrays. `at()` is a plain path, and does find it; reading fails.
- A number stored as `1.0` is the variant `1`, as in the filters of MongoDB, and `true` is not. In both cases, reading and
  writing agree.
- `UniqueIndex()` is not accepted inside a variant, because the others would count as null and clash with each other. A
  partial index is declared in `indexes()`. The error comes from `declared_indexes()`, which needs no connection, and not
  from the definition of the class.
- The discriminator cannot be a member of an `Enum`: Pydantic does not convert the stored text into the member when the
  type is `Literal[Color.RED]`.

## Performance

CPU time, in microseconds. In models without unions the differences are 2 % or less, within the noise of the measurement.

| Step (`benchmarks/run.py --offline`) | Before | After |
| --- | ---: | ---: |
| Compile a filter by id | 7.44 | 7.49 |
| Compile an update | 12.07 | 12.31 |
| Read a document with 50 embedded models (`decode`) | 20.40 | 20.28 |
| Encode it | 24.95 | 25.11 |

With a list of 50 elements of two variants, reading goes from 49 to 59 µs. About 5 µs are Odeem choosing the variant
(0.1 µs per element), and the rest is Pydantic's validation. Encoding costs the same.
