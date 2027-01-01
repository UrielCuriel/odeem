# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/). During 0.x any release can break the API; breaking
changes are listed here with how to migrate.

## 0.1.0a3 — 2027-01-01

### Breaking changes

- `inc()` raises an error if the result can go past a limit of the field, such as `ge=0`. Pass `limits="check"` to leave out the documents where it would, or `limits="ignore"` to write it as before. ([#76](https://github.com/UrielCuriel/odeem/pull/76))

### New and changed

- Add `Model.insert_many()`, which validates and inserts many documents at once and returns their entities. ([#26](https://github.com/UrielCuriel/odeem/pull/26))
- Add `PartialWriteError`, which tells which documents of a bulk write were rejected, and why. `insert_many` is now a reserved name in a model. ([#26](https://github.com/UrielCuriel/odeem/pull/26))
- Creating entities from a contract is faster. ([#26](https://github.com/UrielCuriel/odeem/pull/26))
- Add `Model.save_many()`, which saves the changes of many entities at once. It is faster than `save()` in a loop from MongoDB 8 on. `save_many` is now a reserved name in a model. ([#28](https://github.com/UrielCuriel/odeem/pull/28))
- A field can hold one of several embedded models: `Annotated[Card | Transfer, Field(discriminator="kind")]`, also in a list or with `None`. `at()` takes a field of any of them, and `FieldMeta.variants` describes them. ([#30](https://github.com/UrielCuriel/odeem/pull/30))
- Several models can share a collection: mark a field of the base model with `Kind()`, and pass `kind=` to each subclass. The base model reads each document as its own class. ([#31](https://github.com/UrielCuriel/odeem/pull/31))
- A subclass can declare an inherited field again, for example to change its default, without a warning from Pydantic. ([#31](https://github.com/UrielCuriel/odeem/pull/31))
- Add `update().or_insert()`: change a document, or insert it if there is none, in one atomic command. A counter can start from any number. ([#34](https://github.com/UrielCuriel/odeem/pull/34))
- Add `Model.upsert_many()`, which sends many of them at once. `upsert_many` is now a reserved name in a model, and `__odeem_new` a reserved BSON name. ([#34](https://github.com/UrielCuriel/odeem/pull/34))
- Aggregations: declare a `Group` with `key()`, `trunc()`, `count()`, `sum()`, `avg()`, `min()` and `max()`, and run it with `find().group()`. `unwind=` groups the items of a list. A stored value of a type that the model does not accept raises `StoredTypeError`, instead of being left out of the result. ([#37](https://github.com/UrielCuriel/odeem/pull/37))
- `find().aggregate(stages, Model)` runs aggregation stages written by hand in the active scope and transaction, and validates their result. ([#37](https://github.com/UrielCuriel/odeem/pull/37))
- The base model of a collection with `Kind()` fails with `UnknownKindError` in `count()`, `select()`, `update()` and `delete()` if they reach a document of an unknown kind. ([#64](https://github.com/UrielCuriel/odeem/pull/64))
- `any_kind()` lets those operations use the whole collection. ([#64](https://github.com/UrielCuriel/odeem/pull/64))
- An update inside an embedded model that is not stored no longer creates an incomplete one, which could not be read. The document does not match, unless the update gives all the required fields. ([#76](https://github.com/UrielCuriel/odeem/pull/76))
- `save()` writes an embedded model whole if its field has a validator and the model has no `Revision()`. Two concurrent changes could store a value that the validator rejects. It raises `UnknownFieldsError` if the embedded model has stored fields that are not declared. ([#76](https://github.com/UrielCuriel/odeem/pull/76))
- `matches()` asks for several conditions of the same item of a list, or of one variant of a union: `Order.attempts.matches(Card.last4.eq("4242"), Card.amount.gt(990))`. ([#101](https://github.com/UrielCuriel/odeem/pull/101))

### Fixed

- Fields declared as `Literal[Color.RED]`, with members of an enum, can be read again after being stored. ([#32](https://github.com/UrielCuriel/odeem/pull/32))
- Entities read with `to_list()` take up to 31% less memory: what `save()` compares against is kept as BSON. ([#33](https://github.com/UrielCuriel/odeem/pull/33))
- Reading lists of documents with many embedded models takes about a third less CPU, and projections to a contract about a fifth less. ([#36](https://github.com/UrielCuriel/odeem/pull/36))
- `PartialWriteError` has a `WriteConcernError` as its cause when the documents that were written did not reach the write concern asked for. ([#51](https://github.com/UrielCuriel/odeem/pull/51))
- An update that writes inside an embedded model is rejected if the field has a validator in `Annotated`, which it would skip. ([#52](https://github.com/UrielCuriel/odeem/pull/52))
- An update that writes inside the items of a list or a dict is rejected when it compiles. MongoDB silently ignored some of them. ([#52](https://github.com/UrielCuriel/odeem/pull/52))
- Reading documents that lack fields with a default takes about a quarter less CPU, and lists of embedded unions about a third less. ([#54](https://github.com/UrielCuriel/odeem/pull/54))
- A contract can expose an embedded model that contains itself. It raised `RecursionError`. ([#57](https://github.com/UrielCuriel/odeem/pull/57))
- If a cursor fails to close at the end of a context, the others are closed and the operations in progress are awaited before the error is raised. ([#57](https://github.com/UrielCuriel/odeem/pull/57))
- `at()` is rejected on a dict or a list of lists, where MongoDB finds nothing. ([#62](https://github.com/UrielCuriel/odeem/pull/62))
- A union or a `Kind()` with numeric values reads `1.0` as `1`, and no longer reads `true` as `1`. ([#62](https://github.com/UrielCuriel/odeem/pull/62))
- An update inside a variant no longer reaches a document whose discriminator is stored in an array. ([#65](https://github.com/UrielCuriel/odeem/pull/65))
- `at()` is rejected in a type where it would find only some of the documents, such as `Card | dict[str, Card]`. ([#65](https://github.com/UrielCuriel/odeem/pull/65))
- A subclass with `kind=` can change the default of an inherited field whose limits are written with `Field()`. ([#75](https://github.com/UrielCuriel/odeem/pull/75))
- A text path reaches a field shared by the variants of a union when its limits are written with `Field()`. ([#75](https://github.com/UrielCuriel/odeem/pull/75))
- `contains()` accepts fields of type `set`, `frozenset` and `tuple[X, ...]`, also in `filter_by()`. ([#94](https://github.com/UrielCuriel/odeem/pull/94))

## 0.1.0a2 — 2026-12-28

### Fixed

- `select()` no longer fails when a field read through a nested contract is null. ([#15](https://github.com/UrielCuriel/odeem/pull/15))

## 0.1.0a1 — 2026-12-28

First experimental release.

- Models with typed field references (`Attr`) and public metadata, usable without a connection.
- Contracts for creation, partial updates and output, declared or dynamic.
- `OdeemContext`, resolved at execution time and isolated per task, and `transaction()`.
- `find`, `insert`, `update`, `delete`, `one_and_return`, `count`, `explain` and `stream`.

### Breaking changes

- A `Model` can no longer have fields named `save` or `replace`. Rename the field and keep its
  stored name with `BsonName`. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- A `Model` can no longer have fields named `indexes` or `inspect_indexes`. Rename the field and
  keep its stored name with `BsonName`. ([#6](https://github.com/UrielCuriel/odeem/pull/6))

### New and changed

- `entity.save()` sends only the fields that changed since the entity was read. It never recreates a deleted
  document. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- `Revision()` marks a managed counter for optimistic concurrency: an outdated `save()` or `replace()` raises
  `RevisionConflictError`. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- `entity.replace()` overwrites the whole document, and refuses to erase fields the model does not declare
  unless you pass `drop_unknown=True`. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- `save_command()` shows what `save()` would send, without a connection. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- Sets are stored in a stable order. ([#5](https://github.com/UrielCuriel/odeem/pull/5))
- `Model.indexes()` declares compound, partial, unique, sparse and expiring indexes with typed fields.
  `inspect_indexes()` compares them with the ones in MongoDB and never changes anything. ([#6](https://github.com/UrielCuriel/odeem/pull/6))
- `Ref[User]` stores the identity of another document, checked statically against the model. Nothing is loaded
  until you call `load_refs()`, which uses a single query. ([#8](https://github.com/UrielCuriel/odeem/pull/8))
- `query.page(size, after)` returns a page and the cursor of the next one. The identity breaks ties, so documents
  that do not change are neither repeated nor skipped. ([#10](https://github.com/UrielCuriel/odeem/pull/10))

### Fixed

- Reading and writing documents takes less CPU, above all with many embedded models: field types are inspected once per model instead of once per value. ([#11](https://github.com/UrielCuriel/odeem/pull/11))
