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

- A plain model is stored, read, saved and queried without changing it.
- Nothing is stored that the Odeem model, or the plain one, does not declare as persistent.
- Subdocuments that Beanie wrote for these models can be read, if BSON has their types.
- Its fields can be used in queries, updates and indexes, and type checkers understand them.
- Applications that do not use it pay nothing.

## Proposal

### What it shares with `Embedded`

A `BaseModel` in the type of a field is an embedded model, also inside a list, a dict, a union or another plain model.
Both have the same metadata, so most of what Odeem guarantees for `Embedded` applies:

| Operation | Behaviour |
| --- | --- |
| Encoding | Field by field with the BSON codec, never `model_dump()`: `ObjectId`, dates and `Decimal` keep their type |
| Reading | Validated by Pydantic, and the result is an instance of the plain model |
| `save()` | Sends only the fields that changed inside it, and does not erase stored fields that it does not declare |
| `@model_validator` | `save()` needs `Revision()`, as with an `Embedded` that has one |
| `update()` | `set()` takes the whole value or one of its fields |
| Unions | Need a discriminator, by the [same rules](discriminated-unions.md) |

It is not a full equivalent. These are the differences, and each has its section below:

| | `Embedded` | Plain model |
| --- | --- | --- |
| Name in MongoDB | Field name or `BsonName()` | Alias or field name |
| `Field(exclude=True)` | Stored | Not stored |
| Instance of an undeclared subclass | Stored with its extra fields | Error |
| In a contract | Accepted, because it forbids unknown input | Only if it forbids unknown input at every level |
| Reference to a field | `Address.city` | `path(Address, lambda a: a.city)` |

The issue suggests that `save()` could send the value whole, like a list. Comparing its fields costs no extra code,
and two processes that change different fields do not overwrite each other.

A type without a BSON encoding, such as `date`, is rejected when the Odeem model is defined, and the error names the
field of the plain model. This extends the check that [#93](https://github.com/UrielCuriel/odeem/pull/93) adds: that
check rejects every plain model, and this design replaces that part with a look inside it.

### Names in MongoDB

A plain model cannot say `BsonName()`. **Each field is stored under its Pydantic `alias`, or under its name if it has
none.** It is what Beanie does. With field names instead, an existing `postalCode` would be an unknown field, and
`postal_code` would be read as `None` without any error.

```python
class Address(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    city: str
    postal_code: str | None = None

# {"address": {"city": "Rome", "postalCode": "00100"}}
```

There is one route in each direction, and no fallback from one name to another:

1. **The stored name** is `alias`, written or generated. `serialization_alias` and `validation_alias` alone do not
   count; Beanie does not use them either.
2. **Writing** goes from field to stored name. **Queries, updates, indexes and the guards of a union** use that same
   name, from the same metadata.
3. **Reading** goes from stored name to field name first. Pydantic then validates with `by_alias=False, by_name=True`,
   as [#99](https://github.com/UrielCuriel/odeem/pull/99) does for `Embedded`. An alias is never looked up, so
   `AliasChoices`, `AliasPath`, and the configuration of the model about names have no effect on stored data.

So it is enough that stored names are unique in each model. Checked in the prototype: two fields whose aliases are
each other's names keep their values, also when one of them is the discriminator of a union, and a model with only
`AliasChoices` and `AliasPath` is read.

These are errors when the class is defined, and they name the model and the fields:

- Two fields with the same stored name.
- A name that BSON or a path cannot use: empty, starting with `$`, with a dot or a null character, or reserved by
  Odeem. One function checks it for `alias` and for `BsonName()`, which today accepts the null character.

Two consequences go in the guide:

- A `mode="before"` validator receives field names when a document is read or saved, and aliases when the data comes
  from outside. With Beanie it receives the stored names. A validator that only looks for aliases has to accept both.
- **Changing an alias changes where the value is stored.** Odeem keeps no copy of the previous names, so it cannot
  detect it. The old value is not erased: it becomes an unknown field, which `save()` keeps or refuses to overwrite.
  But an optional field reads as its default until a [migration](migrations.md) renames it. The guide will show a test
  that fixes the names of `metadata(Address).by_bson`, so that the change fails in CI and not in production.

### Excluded fields

**`Field(exclude=True)` means that the field is not stored**, as in Beanie. Such fields may hold credentials or
temporary values, and an application that moves to Odeem must not start storing them.

- The field is not in the metadata: it is not encoded, it has no path, and a contract cannot declare it.
- It needs a default, because a stored document never has it. A required one is an error when the class is defined.
- Reading gives the default. The instance that was saved may keep its value in memory, but nothing depends on it.
- A stored value under that name is an unknown field: never read, and never erased without an error.
- `exclude_if`, which depends on each value, is an error when the class is defined.

It is about storage only. It does not say who may see the field, and a field that is stored but should not be exposed
needs `Embedded` with `Internal()`.

### Subclasses

A field of type `Address` accepts an instance of a subclass, because Pydantic does. Storing it would write fields that
nobody declared. **Encoding requires the exact class, or one of the variants of the union**, and anything else raises
an error that names the field and the two classes, and never a value. It applies at every level, to lists and dicts,
to operands of `eq()` and `set()`, and to a plain model in a field of type `Any`.

Writing only the declared fields was the other option. It loses data without saying so.

### Contracts

A contract rejects unknown input and internal fields at every level. A plain model ignores unknown input by default,
so it cannot be accepted there just because the field is selected:

- **A nested contract is the general way.** `Contract[Address]` accepts a plain model as its source, with the usual
  rules: it lists the fields, forbids unknown input, inherits the constraints of `Annotated`, and projects only those
  fields.
- **The plain model itself** is accepted only if it and every model inside it have `extra="forbid"`. Otherwise the
  contract fails when it is defined, and the error proposes the nested contract. The same goes for `Model.contract()`.
- A plain model has no `Internal()`. If it is accepted, all of its stored fields are part of the contract.
- What leaves through a contract is serialized by Pydantic, with the serializers of the plain model if it is used
  itself. They never affect what is stored.

```python
class AddressInput(Contract[Address]):
    city: str


class CustomerInput(Contract[Customer]):
    id: str
    address: AddressInput
```

An entity is not a boundary: `Address(...)` built by the application follows its own configuration.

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
- The function is code of the application, never input. It runs once, when `path()` is called, with an object that
  only records names, and never receives a document.
- The result must come from that object, and every name must be a stored field of the declared model. Anything else
  raises `InvalidQueryError`: a method such as `a.model_dump`, an excluded or computed field, a call, a comparison, an
  index, or the object of another `path()`.
- The object has no public attribute of its own, so no field can collide with one. Pydantic does not allow fields that
  start with an underscore.

### What is rejected

These are errors when the Odeem model is defined, because accepting them would lose data or store something
unexpected:

| Plain model | Why |
| --- | --- |
| `extra="allow"` | Its extra values have no declared type, and the codec only stores declared fields |
| `RootModel` | It is not a document by itself: it would be stored as `{"root": ...}`, and Beanie stores its content |

Beanie stores the two of the table. They can be accepted later without breaking anything, with a design that says how
their content is compared and queried.

Metadata of recursive and generic models always ends, because each class is resolved once. A recursive `type` alias,
such as `type Tree = list[Tree] | Address`, ends today in `RecursionError`, also without plain models. It becomes an
`InvalidModelError`.

### Other Pydantic features

| Feature | Behaviour |
| --- | --- |
| `extra="ignore"`, the default | Unknown stored fields are not in the instance. `save()` keeps them, or fails if it has to write over them |
| `computed_field`, private attributes | Not stored, as in Beanie |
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
- `Internal()` and other markers are for `Embedded`. A plain model that needs them should become one.
- `Embedded` still stores the extra fields of an undeclared subclass. Changing it is a fix of its own.
- `odeem-filters` does not change: exposing fields of plain models to clients is left out.

## Performance

Which models are plain, their names, and the classes that each field accepts are resolved once per class. Measured in
the prototype, with the checks above, per document with a list of 20 embedded models, CPU time, 10th percentile of 60
rounds:

| Model | Encode | Read |
| --- | ---: | ---: |
| `Embedded`, 4 fields | 45.4 µs | 18.4 µs |
| Plain, 4 fields | 45.1 µs | 18.2 µs |
| `Embedded`, 5 fields | 46.2 µs | 23.3 µs |
| Plain, 5 fields with aliases | 46.8 µs | 34.0 µs |

Without aliases, a plain model costs the same as an `Embedded`. With them, reading costs 46 % more, because the keys
have to be renamed before Pydantic validates, and the path that does not copy stored values cannot be used. Giving
Pydantic the stored names avoids that cost, but then an alias can match the name of another field, so correctness
wins. The implementation has to show, with `benchmarks/run.py`, that models without plain ones do not get slower.

## Compatibility

Nothing that works today changes: these models could not be stored. `path` is a new public name. The 592 core tests
that ran pass on the first prototype, against a replica set; those that need a standalone server were not run.

## Questions for the reviewer

`path()`, and leaving `extra="allow"` and `RootModel` for later, were supported in the first review. What remains:

1. Is it enough that a changed alias is documented and can be fixed by a test, given that Odeem cannot detect it?
   Recommended: yes. The alternative is to store by field name and migrate every Beanie document that uses aliases.
2. Is `exclude=True` not stored, and an error without a default? Recommended: yes.
3. Does a contract accept a plain model itself only if it forbids unknown input at every level? Recommended: yes.

## Acceptance tests

- Insert, read, `save()`, `replace()`, `save_many()` and upsert of a plain model alone, optional, in a list, in a
  dict, in a union and inside another plain model, checking what MongoDB stores.
- Documents written by Beanie, with and without aliases, are read, changed and saved.
- Names: written and generated aliases, crossed aliases, `AliasChoices`, `AliasPath`, each configuration of
  `validate_by_name` and `validate_by_alias`, a renamed discriminator, a before validator, and each rejected name for
  `alias` and `BsonName()`.
- The same field gives the same stored name in a query, an update, an index and the guard of a variant.
- Excluded fields with an invented secret: it is not in the stored document, in any command, or in any error, at every
  level and in every way of writing. A stored value under that name survives.
- Subclasses at every level, in operands and in `Any`: an error without values, and nothing written.
- Contracts: unknown input at two levels, a plain model that forbids it and one inside that does not, constraints and
  validators in `Annotated`, projection, and serializers that do not change what is stored.
- A stored field that the plain model does not declare survives a `save()`, and replacing a list or a dict that has
  one fails.
- A field without a BSON encoding, at two levels, fails when the class is defined and names its path.
- `path()` in `where()`, `set()`, `inc()`, indexes and variants; deep and recursive paths; every invalid result; and
  the static cases above in the three type checkers.
- Recursive models, generics, recursive unions and recursive `type` aliases end, with a result or a clear error.
- The fast reading path and the complete one give the same entity.
- The cost of models with and without plain ones, in the pull request.
