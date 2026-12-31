---
title: Append-only models
description: "append_only=True: a model whose documents are inserted and read, and never changed or deleted"
author: Claude, for Uriel
created: 2026-12-31
updated: 2026-12-31
status: In Review
tags:
  - writes
  - metadata
---

# Append-only models

- Requested in [issue 88](https://github.com/UrielCuriel/odeem/issues/88)
- Evidence: a throwaway prototype on MongoDB 8. The feature is not written

## Problem

Audit logs and event histories must only grow. Today a class can only refuse the methods that it overrides, and there
are more ways to write than it seems. With `save()` and `replace()` overridden to fail, these still change the stored
document:

| Operation | Stored document |
| --- | --- |
| `save_many()` | Changed: it does not call `save()` |
| `update()`: `one()`, `many()`, `one_and_return()` | Changed |
| `delete()`: `one()`, `many()` | Deleted |
| `update()...or_insert()` and `upsert_many()`, with changes | Changed |

Overriding all of them is possible, but every application has to know the list, and the next way to write that Odeem
adds would skip it without a word.

## Proposal

```python
class Log(Model, collection="log", append_only=True):
    id: Attr[str]
    text: Attr[str]

await Log.insert(Log(id="1", text="original"))  # works
await Log.update().where(Log.id.eq("1")).set(Log.text, "changed").one()
# AppendOnlyError: Log is append-only: update() would change stored documents
```

| Operation | Append-only model |
| --- | --- |
| `find()`, `count()`, `select()`, `page()`, `aggregate()`, `load_refs()` | As always |
| `insert()`, `insert_many()` | As always |
| `or_insert()` without changes, also in `upsert_many()` | As always: it inserts the document or leaves the stored one as it is |
| `or_insert()` with changes | `AppendOnlyError` |
| `update()`, `delete()`, also with `any_kind()` or `without_model_validators()` | `AppendOnlyError` |
| `save()`, `save_many()`, `replace()`, `save_command()` | `AppendOnlyError` |

- **It fails before anything is sent**, and without needing an active context. `compile()` fails too, so a test
  without a database finds the mistake.
- **It depends on the operation, never on the data.** `save()` fails even if nothing changed, and `save_many([])` even
  if it is empty. Otherwise the mistake would only appear on the day there is something to write.
- `Log.update()` alone does not fail, because `or_insert()` starts there. The error comes when it is compiled or run.
- `AppendOnlyError` is an `InvalidQueryError`. Its message names the model and the operation, never a value.
- Assigning to a field in memory still works, as in any model; it just cannot be stored. To forbid that too, Pydantic
  already has `ConfigDict(frozen=True)`, which works with `Model`.

**Inserting once.** An event that may arrive twice is the most common write in these collections, and
`Log.update().where(Log.id.eq(id)).or_insert(log)` already solves it. In the prototype, the stored document was
identical byte by byte afterwards, so there is no reason to forbid it.

### Metadata

`metadata(Log).append_only` is a `bool`, and `describe()` has it as `"append_only"`. It is a new key, so the format of
`describe()` stays at 1.

### Inheritance and shared collections

- **A subclass inherits it and cannot turn it off.** `append_only=False` under an append-only base raises
  `InvalidModelError`. A common base for all the audit models is thus enough, and reading the base is enough to know
  what its subclasses do.
- **With `Kind()`, it belongs to the whole collection.** It is declared in the base model, or in one that the base
  inherits from. A single kind that asks for it raises `InvalidModelError` when it is defined, like an `UpdatedAt()`
  that only a subclass has: otherwise `Event.delete()` could delete the documents of an append-only `Payment`.
- **Two unrelated models that name the same collection do not have to agree.** Odeem has no registry of models with
  which to check it, and the difference is useful: it is the way to do maintenance, below.

### When something has to be deleted after all

A legal request to erase data, or a mistake in production, needs a way out. There are three, and none is a flag on the
query:

- **Another model for the same collection**, without `append_only`. It keeps validation and types, and it lives where
  it is used, so that whoever reviews the code sees it:

  ```python
  class LogUpkeep(Model, collection="log"):
      id: Attr[str]
      text: Attr[str]
  ```

- **A migration.** The steps of `odeem-migrations` name a collection, not a model, and keep working as they do today.
  Adding a field to old documents is what they are for.
- **An index with `expire_after`**, for a retention period. It can be declared in an append-only model, and MongoDB
  does the deleting.

### Seeds

`Seed(Log, ...)` adds the missing documents as always. `Seed(Log, ..., update=...)` raises `InvalidSeedError` when it
is built. Without that check, the seed would insert the missing documents of a batch and then fail when updating the
others.

## What it guarantees, and what it does not

It guards against mistakes in code that uses the model. **It is not a permission**: PyMongo, another application,
another model or a migration can still write. The guide has to say so next to the first example.

The real permission is a MongoDB role with only `find` and `insert` on the collection. Tested with such a role on
MongoDB 8:

| Operation | `find`, `insert` | `find`, `insert`, `update` |
| --- | --- | --- |
| `insert()`, `insert_many()` | Works | Works |
| `or_insert()` without changes | Rejected by MongoDB | Works |
| `delete()` of a normal model | Rejected by MongoDB | Rejected by MongoDB |

So with the strict role a repeated event is inserted with `insert()`, and the `DuplicateKeyError` is caught.

## How a new way to write is not forgotten

This is the reason to have it in Odeem, so it does not depend on anyone's memory:

- `push()`, `add_to_set()`, `pull()` ([#97](https://github.com/UrielCuriel/odeem/pull/97)) and `each()`
  ([#104](https://github.com/UrielCuriel/odeem/pull/104)) are changes of an `update()`, so the check already covers
  them.
- A test goes through the public methods of `Model`, `Update`, `Delete` and `Upsert`, and fails if one is not in its
  list of those that write and those that do not. For the first group, it checks that nothing reaches MongoDB.

## Cost

The check reads one attribute of the class per operation, not per document: about 0.005 µs, when compiling a
`delete()` takes 1.1 µs and an `update()` 3.7 µs. Reads and inserts do not go through it. The other models only pay
that attribute.

An append-only entity could also skip the copy that `save()` compares with. Measured by reading 10 000 log entries of
167 bytes:

| | With the copy | Without it |
| --- | ---: | ---: |
| `to_list()`, CPU per document | 5.6 µs | 5.5 µs |
| `to_list()`, memory per document | 2482 bytes | 2273 bytes |
| One by one, CPU per document | 5.3 µs | 4.5 µs |

**It is left out.** It saves 8 % of the memory of a list and almost none of its time, in exchange for a second way of
loading an entity. It can be added later without changing anything public.

## Alternatives

- **Overriding the methods in a mixin of the application.** It is what can be done today, with the problem above.
- **A base class, `AppendOnlyModel`, whose methods return `Never`,** so that type checkers reject the call. Only
  Pyright reports it; mypy and ty accept it without a word. `or_insert()` would need another entry point, since it
  starts with `update()`.
- **A check in the context, on every command that is sent.** It would also see the writes of PyMongo that go through
  it, but it would need to know which collections are append-only, and that is the registry that Odeem does not have.
- **An explicit flag, such as `Log.delete().allow_append_only()`.** It is short, and for that reason it would end up
  in normal code. It can be added later; removing it could not be done without breaking applications.
- **Fields that cannot change after the insert.** Useful, and a different feature: it needs rules for `save()`, for
  `replace()` and for embedded models. It would have its own design.

## Questions to approve

1. Should `or_insert()` without changes be allowed? Recommended: yes, it never changes a stored document.
2. Is another model for the same collection enough as the way out, with no flag? Recommended: yes.
3. With `Kind()`, all the collection or nothing? Recommended: yes. Allowing it in one kind later breaks nobody.

## Acceptance tests

- Each operation of the table, with a listener that checks that no write was sent, and the stored document compared
  byte by byte.
- The errors appear without a context, and in `compile()`.
- `save()` without changes and `save_many([])` fail.
- `or_insert()` without changes, alone and in `upsert_many()`, when the document exists and when it does not. An
  `upsert_many()` where only one has changes writes nothing.
- Inheritance with and without `Kind()`: it is inherited, it cannot be turned off, and a single kind cannot ask for
  it.
- `any_kind()` does not get around it.
- Another model for the same collection can delete.
- `metadata()` and `describe()`.
- The list of public methods described above.
- `Seed` with and without `update`.
- The cost of `compile()` is measured again.
