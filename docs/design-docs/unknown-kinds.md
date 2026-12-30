---
title: Unknown kinds in the base model
description: "What the base model of a collection does with documents of a class that it does not know"
author: Claude, for Uriel
created: 2026-12-30
updated: 2026-12-30
status: Implemented
tags:
  - queries
  - metadata
---

# Unknown kinds in the base model

- Approved by Uriel (2026-12-30), both questions included
- It changes a decision of [Inheritance in one collection](inheritance.md)

## Problem

A process only knows the kinds of the classes it has imported. If the collection has others, because of a deployment in two
steps or a module that was not imported, the base model did two different things:

| Operation of `Event`, before this design | With an unknown kind |
| --- | --- |
| `to_list()`, `one()`, `page()`, `stream()`, `load_refs()` | Fails with `UnknownKindError` |
| `count()` | Counts it |
| `select(Contract)` | Returns it as a contract of the base |
| `update()`, `delete()` | Changes or deletes it |
| `insert()`, `insert_many()`, `save()`, `replace()` | Does not apply: they receive an instance of a known class |

So `Event.delete().where(Event.user.eq("a")).many()` can delete documents that the same process refuses to read. An
`update()` can also skip a `@model_validator` of the class it does not know.

## Proposal

The base fails in all of them. If the filter reaches a document of an unknown kind, the operation raises
`UnknownKindError` and writes nothing.

- **`update()` and `delete()`** first look for one document that meets the filter and has another kind,
  `{"$and": [filter, {"$nor": [known]}]}`. If there is none, the write is sent with `known`, which is
  `{"kind": {"$in": kinds, "$not": {"$type": "array"}}}`.
- **`count()`** counts the known and the unknown kinds apart, in one aggregation, and fails if there is any of the
  second. The approved text had two steps; one pass is faster and gives the same result.
- **`select()`** asks for the kind too, and fails when it receives an unknown one. It needs no other query.
- A document without the field, or with another type in it, counts as unknown. So does an array with a known kind inside:
  `$in` alone would match it, and it cannot be read. `Click` leaves it out of its writes for the same reason.
  Its reads only ask for `kind = "click"`, so that `count()` can be answered from an index: loading such a document fails,
  and `count()` and `select()` of `Click` include it.
- `one()` and `one_and_return()` fail if the filter reaches any unknown document, even if there are known ones to choose
  from. Which one MongoDB would pick is not predictable.
- **`one_and_return()`** does the same as `update()`. It loads the class, so it does not accept `any_kind()`.
- **`any_kind()`** says that the whole collection is meant: `Event.delete().any_kind().where(Event.kind.eq("old"))`. It is
  needed to clean up the documents of a class that no longer exists. It is available in the four operations of the table
  that do not load the class.
- `compile()` cannot do the check, because it does no IO. It shows the filter of the write, with `$in`.
- `Click` and models without `Kind()` do not change, nor pay anything.

## What is guaranteed

- **A write never changes a document of an unknown kind**, whatever happens at the same time, because the condition is in
  the write itself.
- **An unknown document that is there when the check runs makes the operation fail, before writing.**
- One that arrives, or changes its kind, between the check and the write is left out without an error: the result is the
  one of an operation that ran before it arrived. In a transaction both steps see the same data, so it cannot happen.
- `count()` is a single command, but outside a transaction MongoDB does not promise a snapshot of a collection that is
  being written, with or without `Kind()`.
- The kinds are those registered when the command is compiled, and the check uses the same list as the write.
- `any_kind()` is only used when it is written. It is never a retry, and it removes no other condition or validation:
  `where()` is still required and a `@model_validator` still blocks an `update()`.

Designs that are still open have to follow the same rule: an aggregation of the base (#38) fails like `count()`, and an
upsert (#40) creates documents, so it needs a class with a kind.

## Cost

Measured on MongoDB 8 with 100 000 small documents, on the same machine, as a median. Only the base model pays it.

| Filter of `update()` | Before | With the known kinds | The check |
| --- | ---: | ---: | ---: |
| By `_id` | 0.96 ms | 1.00 ms | 0.50 ms |
| 200 documents, by index | 3.43 ms | 3.98 ms | 0.97 ms |
| The whole collection, without an index | 26.7 ms | 27.2 ms | 28.8 ms |

`count()` needs the kind, which an index on the filter does not have:

| Filter of `count()` | Before | In two steps | In one pass |
| --- | ---: | ---: | ---: |
| 200 documents, by index | 0.59 ms | 1.58 ms | 0.77 ms |
| The whole collection | 11.1 ms | 33.4 ms | 15.5 ms |

The check cannot use an index on the kind, because of the arrays. It uses the one of the filter.

The worst case is an `update()` or a `delete()` without an index, which doubles. `any_kind()` avoids it.

## What changes for an application

During a deployment, the old version starts to fail in bulk operations through the base as soon as the new one inserts a
kind. It already fails when reading. The order that `inheritance.md` recommends, first the class and then the code that
inserts it, avoids both. It is a breaking change and has to be in the changelog.

## Alternatives

- **Leaving it as today**, documented. It costs nothing and an old version keeps working, but it writes what it cannot
  read.
- **Adding `$in` without checking.** One query, but it leaves documents out without a word, which Odeem never does.
- **Failing only in writes.** `count()` and `select()` would stay cheap, but `count()` would not agree with the length of
  `to_list()`.
- **Checking after the write.** Too late: without a transaction it cannot be undone.

## What does not change

- **A unique index in an intermediate class** stays within each kind. Making it cover all of them needs a partial index with
  `$in`, which MongoDB accepts from 6.0, and that index would have to be rebuilt with each new kind. Whoever needs it
  declares the field in the base.
- **Two families in one collection** find each other as unknown. With this proposal they cannot write to each other either.
- **Renaming or splitting a kind** is a migration, and `any_kind()` lets it be written with the models.

## Questions that were approved

1. Should the base fail in `count()`, `select()`, `update()` and `delete()`? Yes.
2. Is `any_kind()` the right way out? Yes. Without it, only the driver could clean up old kinds.

## Acceptance tests

- Each operation with a future kind, a missing kind and one of another type, checking that nothing was written.
- A filter that does not reach the unknown document works.
- An unknown document inserted between the check and the write stays intact.
- `any_kind()` in the four operations, and rejected where the class has to be loaded.
- Inside a transaction, with two families in one collection, and with a module that was not imported.
- The number of commands of `Click` and of models without `Kind()` stays the same, and the cost is measured again.
