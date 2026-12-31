---
title: Plain Pydantic models as embedded values
description: "Storing a BaseModel that knows nothing about Odeem inside a model, and querying its fields"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: In Review
tags:
  - models
  - codec
---

# Plain Pydantic models as embedded values

- Issue: [#86](https://github.com/UrielCuriel/odeem/issues/86)
- Evidence: a throwaway prototype on `main` at 57dd58a, with MongoDB 8, Pydantic 2.14.4 and Beanie 2.4.0. It is not in
  the repository.

## Problem

Models that several parts of an application share are often plain `BaseModel` classes, in a package that must not
depend on the database:

```python
class Address(BaseModel):
    city: str
    postal_code: str | None = None


class Customer(Model, collection="customers"):
    id: Attr[str]
    address: Attr[Address]
```

Odeem cannot store `Address`. It has to be written again as `Embedded` with `Attr`, or declared twice and converted.
In an application that comes from Beanie, which stores these models as they are, this is the largest part of the
change.

## Goals

- A plain model is stored, read, saved and queried like an `Embedded` one, without changing it.
- Subdocuments that Beanie wrote for these models can be read, if BSON has their types.
- Its fields can be used in queries, updates and indexes, and type checkers understand them.
- Applications that do not use it pay nothing.

## Proposal

### One set of rules

A `BaseModel` in the type of a field is an embedded model, also inside a list, a dict, a union or another plain model.
Everything that Odeem already guarantees for `Embedded` applies, because both have the same metadata:

| Operation | Behaviour |
| --- | --- |
| Encoding | Field by field with the BSON codec, never `model_dump()`: `ObjectId`, dates and `Decimal` keep their type |
| Reading | Validated by Pydantic, and the result is an instance of the plain model |
| `save()` | Sends only the fields that changed inside it, and does not erase stored fields that it does not declare |
| `@model_validator` | `save()` needs `Revision()`, as with an `Embedded` that has one |
| `update()` | `set()` takes the whole value or one of its fields |
| Unions | Need a discriminator, by the [same rules](discriminated-unions.md) |
| Contracts | A contract declares the field with the plain model itself |

The issue suggests that `save()` could send the value whole, like a list. Comparing its fields costs no extra code,
and two processes that change different fields do not overwrite each other.

A type without a BSON encoding, such as `date`, is rejected when the Odeem model is defined, and the error names the
field of the plain model. This extends the check that [#93](https://github.com/UrielCuriel/odeem/pull/93) adds: that
check rejects every plain model, and this design replaces that part with a look inside it.

### Names in MongoDB

A plain model cannot say `BsonName()`. **Each field is stored under its Pydantic `alias`, or under its name if it has
none.**

```python
class Address(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    city: str
    postal_code: str | None = None

# {"address": {"city": "Rome", "postalCode": "00100"}}
```

- It is what Beanie does. With field names instead, an existing `postalCode` would be an unknown field, and
  `postal_code` would be read as `None` without any error.
- Only `alias` counts, whether written or generated. `serialization_alias` and `validation_alias` alone do not change
  the stored name; Beanie does not use them either.
- Pydantic receives each value under its alias, so a `mode="before"` validator sees the same keys as when the data
  comes from outside. If the model does not accept that alias as input, it receives the field name.
- An alias that cannot be a BSON name, because it is empty, starts with `$` or contains a dot, is an error when the
  class is defined. So are two fields with the same name.

The consequence is that **changing an alias changes where the value is stored**, and stored documents need a
[migration](migrations.md). The guide has to say it. `Embedded` does not change: it uses the field name, or
`BsonName()`.

### Paths

`Address.city` does not exist in a plain model, so there is nothing to give to `at()`. A new function, `path()`, makes
the reference:

```python
city = path(Address, lambda a: a.city)

Customer.find().where(Customer.address.at(city).eq("Rome"))
Customer.update().where(Customer.id.eq("ada")).set(Customer.address.at(city), "Oslo")
```

- It returns `FieldRef[Address, str]`, the type that `Card.last4` has in an `Embedded`. Everything that takes one
  accepts it with no change of its own: `at()`, `matches()`, indexes, and variants of a union.
- Pyright, mypy and ty infer the type of the field, through a list, an optional field and a union. The three reject a
  field that does not exist, an operand of another type, and a field of a model that is not there.
- It can go deeper: `path(Address, lambda a: a.geo.lat)`. If `geo` may be `None`, the three checkers reject that; the
  way is `at()` twice, as today.
- The function runs once, when `path()` is called, with an object that only records names. It never receives a
  document. A name that is not a field, or a result that is not a path, such as `a.city == "Rome"` or
  `a.city.upper()`, raises `InvalidQueryError`.

### What is rejected

These are errors when the Odeem model is defined, because accepting them would lose data or store something
unexpected:

| Plain model | Why |
| --- | --- |
| `extra="allow"` | Its extra values have no declared type, and the codec only stores declared fields |
| `RootModel` | It is not a document: it would be stored as `{"root": ...}`, and Beanie stores its content |

Beanie stores both. They can be accepted later without breaking anything, with a design that says how their content is
compared and queried.

### Other Pydantic features

| Feature | Behaviour |
| --- | --- |
| `extra="ignore"`, the default | Unknown stored fields are not in the instance. `save()` keeps them, or fails if it has to write over them |
| `computed_field`, private attributes | Not stored, as in Beanie |
| `Field(exclude=True)` | Stored. It is about `model_dump()`, and leaving it out would lose the value. Beanie does not store it |
| `field_serializer`, `model_serializer` | Not used: they describe JSON |
| Generic, recursive and frozen models | Accepted |
| An `Embedded` inside a plain model | Accepted |

## Alternatives

- **Requiring `Embedded`**, as today, with a clear error. Nothing new to learn, but the packages that share data have
  to depend on Odeem, and moving from Beanie means rewriting every nested model.
- **An opaque value**: stored and compared only whole. Simpler to explain, but a query by city would need the raw
  driver, and equality of subdocuments in MongoDB depends on the order of the fields.
- **Text paths**, `at("city")`. Checked at runtime only, and the result has no type.
- **A lambda directly in `at()`.** Shorter, but in a union it cannot say which variant it means, and indexes and
  `matches()` would need the same change.
- **`fields(Address)` with typed attributes.** Rejected in [ADR-0002](../adr/0002-field-selector.md): for a type
  checker, `fields(Address).city` is `str`.
- **Storing by field name.** The same rule as `Embedded`, and an alias of an API could change without touching the
  database. It reads existing data wrongly without an error, as shown above.
- **Rejecting aliases until the field says which name to use.** Nothing implicit, but the same plain model could then
  be stored in two ways, and metadata would depend on the field and not only on the class.

## Limits

- `date`, `timedelta`, `SecretStr` and URLs are still not stored, so a plain model with one of them is rejected.
  Beanie converts them. This has to be solved for every model, not only for these, in its own design.
- An instance of a subclass of `Address` is stored with the fields of the subclass, and read as `Address`. It already
  happens with `Embedded`.
- A contract rejects unknown input, but inside a plain model its own configuration decides, and by default Pydantic
  ignores it.
- `Internal()`, `Contract[Address]` and other markers are for `Embedded`. A plain model that needs them should become
  one.
- `odeem-filters` does not change: exposing fields of plain models to clients is left out.

## Performance

Which models are plain, and their names, is resolved once per class. Measured in the prototype, per document with a
list of 20 embedded models, CPU time, 10th percentile of 60 rounds:

| Model | Encode | Read |
| --- | ---: | ---: |
| `Embedded`, 4 fields | 56.2 µs | 23.1 µs |
| Plain, 4 fields | 54.7 µs | 23.0 µs |
| `Embedded`, 5 fields | 56.7 µs | 29.2 µs |
| Plain, 5 fields with aliases | 56.7 µs | 29.1 µs |

A plain model costs the same as an `Embedded`. It uses the reading path that does not copy stored values, also with
aliases. The implementation has to show, with `benchmarks/run.py`, that models without plain ones do not get slower.

## Compatibility

Nothing that works today changes: these models could not be stored. `path` is a new public name. The 592 core tests
that ran pass on the prototype, against a replica set; those that need a standalone server were not run.

## Questions for the reviewer

1. Should a plain model be stored under its aliases? Recommended: yes, because existing Beanie data is stored so. It
   is the only answer that is hard to change later.
2. Is `path(Address, lambda a: a.city)` the right way to name a field? Recommended: yes. It is the only one found that
   type checkers understand without a plugin.
3. Can `extra="allow"` and `RootModel` wait? Recommended: yes, unless the application to migrate uses them.

## Acceptance tests

- Insert, read, `save()`, `replace()`, `save_many()` and upsert of a plain model alone, optional, in a list, in a
  dict, in a union and inside another plain model, checking what MongoDB stores.
- Documents written by Beanie, with and without aliases, are read, changed and saved.
- Written and generated aliases, a different `validation_alias`, a model that does not accept its alias, a name that
  BSON does not allow, and two equal names.
- Every row of "What is rejected" and "Other Pydantic features".
- A stored field that the plain model does not declare survives a `save()`, and is never erased without an error.
- A field without a BSON encoding, at two levels, fails when the class is defined and names its path.
- `path()` in `where()`, `set()`, `inc()`, indexes and variants, and its errors; the static cases above in the three
  type checkers.
- The fast reading path and the complete one give the same entity.
- The cost of models with and without plain ones, in the pull request.
