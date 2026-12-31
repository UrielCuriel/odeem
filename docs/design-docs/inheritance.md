---
title: Inheritance in one collection
description: "Several models in one collection, with Kind()"
author: Claude, for Uriel
created: 2026-12-28
updated: 2026-12-29
status: Implemented
tags:
  - metadata
---

# Inheritance in one collection

- Approved by Uriel (2026-12-29)
- Evidence: `packages/odeem/tests/test_inheritance.py`, against MongoDB 8, and case S09 of
  `research/p0/typing/cases/attr.py`

## Decision

```python
class Event(Model, collection="events"):
    id: Attr[Annotated[Id, Generated()]]
    kind: Attr[Annotated[str, Kind()]]
    user: Attr[str]

class Click(Event, kind="click"):
    x: Attr[int]

await Event.find().to_list()   # each document with its class: Click, View...
await Click.find().to_list()   # only the clicks
```

**Sharing a collection is explicit.** Inheriting from a model without `Kind()` works as before: it copies the fields and
has its own collection. With `Kind()`, subclasses that pass `kind=` share the one of the base.

- The kind is stored in a declared field, under any name. It can be filtered, sorted, indexed and requested in a
  contract. There is no hidden field with the class name, because renaming the class would leave documents unread.
- In the subclass, that field is a `Literal` with its only value, which is filled in and cannot be changed.
- **`Click`** adds `kind = "click"` to all its reads and writes, `save()` and `replace()` included.
- **`Event`** adds nothing, and never creates documents: a `Click` is inserted. Its updates respect the
  `@model_validator`s of every subclass.
- A document of an unknown kind fails with `UnknownKindError`. It is usually a module that was not imported.

**Only final classes have a kind.** An intermediate class without `kind=` serves to share fields, but is not queried, and
a model with a kind cannot be extended. Each document is thus of a single class. Querying an intermediate class would need
the list of its subclasses, and would silently leave out those that were not imported.

**The subclass does not change what it inherits**, except the default value. Modification dates and the revision are
declared in the base. Otherwise, a write from `Event` would store values that are invalid for `Click`, or would not raise
its revision.

**Indexes.** Those a subclass declares are partial: they only cover its documents. A `UniqueIndex()` of `Click` does not
clash with the documents of `View`, which do not have the field. `inspect_indexes()` gives the same from any of the
classes.

- One declared in an intermediate class is repeated for each kind, so it is unique within each of them and not among all.
- The indexes of a kind that was not imported appear as `additional`, and are never proposed for deletion.

**One base model per collection.** Two unrelated base models can name the same collection, but each finds the documents of
the other as an unknown kind. **Renaming a kind** changes stored data, so it needs a migration; until then the base cannot
read the old documents.

**Two versions of an application in the same collection.** A process only knows the kinds of the classes it has imported,
so during a deployment the old version finds documents of a kind it does not know:

- Reading through the base fails with `UnknownKindError`, in a list, a page, a stream or `load_refs()`. Leaving the
  document out would be silent. A contract of the base does not load the class, so it returns it with its kind.
- `count()`, `update()` and `delete()` of the base also reach it. They depend only on what the base declares, which no
  subclass can make stricter, and they raise the revision, so an outdated `save()` of the new version fails.
- The exception is a `@model_validator` in the new subclass that relates inherited fields to its own. The old version
  does not know it and cannot reject the update.

So a new kind is deployed in two steps: first the class, everywhere; then the code that inserts it. An operation that must
stay within the kinds a process knows says so: `where(Event.kind.in_(list(metadata(Event).kinds)))`. Odeem does not add
that condition by itself, because it would leave documents out without a word.

[Unknown kinds in the base model](unknown-kinds.md) makes these operations fail too. It is approved, and
not implemented yet.

## Alternatives

- **A hidden field with the class name:** less code, but it ties the data to the name and does not show in the metadata.
- **Repeating `kind: Attr[Literal["click"]]` in each subclass:** Pyright and ty reject it, because it changes the type of
  a mutable attribute.
- **A union of models in the query, without a base class:** there is nowhere to declare the indexes or the common fields.

## Consequences

- The base knows its subclasses because they register when they are defined. It is Odeem's only registry of models, exists
  only when `Kind()` is used, and stores no connection.
- When a `Click` is built by hand, type checkers ask for `kind="click"`, just as they already ask for `id`. It is not
  needed at runtime, nor with a contract.
- Pydantic warns when a subclass declares an inherited field again, because it sees the reference `Event.kind`. Odeem
  silences that warning for inherited fields, with a metaclass derived from `type(BaseModel)`.
- Changing a document's kind means deleting it and inserting another.
- `Event.find().select(...)` projects a contract of `Event`. Projecting a different contract per kind is left for later;
  meanwhile, the entities are read and validated against a union of contracts.

## Performance

Models without `Kind()` read and encode as before. Compiling an update goes from 11.1 to 11.9 µs, within an operation that
spends about 600 µs of CPU with the server.

Those that use it, in microseconds of CPU and without a server:

| Step | Plain model | One kind | Base model, with two kinds |
| --- | ---: | ---: | ---: |
| Load 1000 documents with 4 fields | 2437 | 2610 | 2908 |
| Compile 100 filters by id | 737 | 819 | — |

`Click.find()` filters by kind. If a single kind is queried often, an index that starts with that field, or one declared
in the subclass, is worth having; Odeem creates none.
