---
title: Data migrations and seeds
description: "Data migrations and seeds, in the odeem-migrations package"
author: Claude, for Uriel
created: 2026-12-28
updated: 2026-12-30
status: In Review
tags:
  - migrations
---

# Data migrations and seeds

- Status: migrations accepted by Uriel (2026-12-28). He asked for seeds later (2026-12-29); their design is waiting for
  approval
- Evidence: `packages/odeem-migrations/tests/`, against MongoDB 6 and 8, on a replica set and on a standalone server; cost
  with `benchmarks/migrations.py`

## Problem

Changing a model does not change the stored documents. If a required field is new or changes type, the old ones can no
longer be read. One needs to know which they are, write the change, apply it without depending on the rest of the
application, and be able to stop it, continue it or undo it.

## Decision

A separate package, `odeem-migrations`, with a terminal command. The core does not import it, and nothing runs by itself.

```bash
odeem-migrations check                              # which documents the model cannot read, and why
odeem-migrations new price_in_cents --from-models   # a draft with what changed in the models
odeem-migrations up 0002_price_in_cents --dry-run   # what would change
odeem-migrations up 0002_price_in_cents             # applies only that one; without a name, all
odeem-migrations down 0002_price_in_cents           # reverts only that one
```

```python
# migrations/0002_price_in_cents.py
from odeem_migrations import Update

requires = []
up = [Update("products", pending={"price": {"$type": "double"}},
             set={"price": {"$toInt": {"$round": {"$multiply": ["$price", 100]}}}})]
down = [Update("products", pending={"price": {"$type": "int"}},
               set={"price": {"$divide": [{"$toDouble": "$price"}, 100]}})]
```

### Each migration is independent

- It is a file, and its name is its identifier. It does not import the models: it must mean the same when they change.
- It is applied or reverted alone, whatever the order in which the others were applied. Only `requires` limits it:
  applying it first applies those it needs, and one that another applied migration needs is not reverted.
- Two branches can add migrations at the same time. There is no single chain to redo when they are merged.
- What the command does also exists as a function, to use it from a script or a test.

### Starting from the models

- `check` validates what is stored with the current models, and counts the problems by field and kind of error, without
  showing values. It also serves to check that a migration ended well.
- `new --from-models` compares the models with `migrations/models.json`, which describes how they were, and writes the
  steps. Only what the old documents need counts.
- It does not guess. What only a person knows is left as `TODO`, and the file does not load until it is decided. A possible
  rename is mentioned in a comment. What deletes data goes in a second file.

### Steps

| Step | What it does | Undone by itself |
| --- | --- | --- |
| `AddField` | Gives a value to the documents that lack the field | Yes |
| `Rename` | Renames. Fails if a document has both names | Yes |
| `Update` | Computes fields inside MongoDB | |
| `Transform` | Computes fields with a Python function, without overwriting simultaneous changes | |
| `Run` | Runs your own code, for example across collections | |
| `DropField`, `DropIndex` | Delete a field or an index | |

### Stopping and continuing

Each step knows which documents it has left. In `Update` and `Transform`, `pending` says so: a filter that a changed
document no longer matches. Continuing is repeating the command: there is no stored position to go out of date, and
transactions are not needed. It holds for both `up` and `down`.

The rule is checked, because repeating `price * 100` would corrupt the data. `Update` asks MongoDB before writing
anything. `Transform` checks it with the first document, and after each batch. `Run` must leave its count at zero.

### Reverting

`down` has the steps that undo the migration, with the same guarantees. `AddField` and `Rename` do not need it. Without
`down`, reverting is an error. What was deleted is not recovered, and the guide explains how to deploy without deleting
until the end.

### Safety

- **Confirmation:** what deletes data or indexes, also when reverting, requires `--confirm` with the migration's name.
- **History:** in the `odeem_migrations` collection. The signature covers the steps, `requires` and `down`, and is stored
  at the start. Continuing or reverting an edited one is an error, unless it is accepted by name with `--accept-edit`. Of a
  function, only the name is checked: comparing its code would give false alarms when the Python version changes.
- **Lock:** one process per database, with the server's clock. It renews itself, and expires after a minute if the process
  dies. Each lock has a higher number than the previous one, and the history rejects whoever arrives with an old one. A
  process that stalls checks its deadline before each write.
- **What the lock does not prevent:** a command already sent to MongoDB can finish after the lock is lost. Two processes
  that apply the same thing do not get in each other's way, because each document checks `pending`. Applying and reverting
  at the same time would mix.
- **Running application:** with `revision="revision"`, each step raises `Revision()`, and a `save()` of what was read before
  fails instead of overwriting the change. The draft writes it if the model has one. It does not protect from whoever does
  not check the revision.
- **Who needs it:** what an applied migration requires is kept in the history, so that it counts when reverting even if its
  file is gone. A record without it, from an older version, is refused until it is accepted: not knowing is not having none.
- **What is left:** at the end, each step counts again and the command says so if anything is pending. It is a warning and
  not an error, because a later step may legitimately undo an earlier one. It does not stop the old code.
  It is counted once the migration is recorded: failing to count cannot make something applied look unfinished.
- **Values:** the command does not show the messages of MongoDB, Pydantic or the project's own code, nor notes that others add
  to an error, because they may have them. In a path, whatever is not the name of a field is `*`, also in `check`. The URL is only taken from
  an environment variable.
- **Durability:** it writes with `majority`, so that a change of primary does not leave something lost marked as applied.

### Indexes

They are still declared in the model. `indexes --create` creates the missing ones according to the
[design of indexes](indexes.md), and never changes or deletes any. It is run after migrating, because a unique one may
need the data already corrected. MongoDB
[only locks the collection at the start and at the end](https://www.mongodb.com/docs/manual/core/index-creation/).

### Seeds: apart from migrations

A migration changes what is already stored. A seed adds data that must exist, such as roles or some examples for
development. They share package, connection and lock, and nothing else: `up` never runs seeds, nor `seed` migrations.

```python
# seeds/roles.py
environments = []        # everywhere; ["dev", "test"] only there
seeds = [Seed(Role, [Role(id="admin", name="Administrator")])]
```

| | Migration | Seed |
| --- | --- | --- |
| Folder and command | `migrations/`, `up` and `down` | `seeds/`, `seed` |
| Repetition | Once per database, with history | As often as needed, without history |
| Models | Does not use them | Uses the current ones and validates with them |
| Going back | `down` | Never deletes |

- **Environments:** a `dev` seed only runs with `--env dev`. Without `--env`, the command names those it skips. Example
  data thus does not reach production by oversight.
- **If the document already exists**, it is left as it is, because someone may have changed it. With `update=True` it
  receives the fields the seed gives and keeps the rest; Odeem still takes care of the revision and the dates.
- **Identity:** the `id`, or the fields in `key` if the `id` is generated. Without a stable identity the seed fails, because
  each run would duplicate the data.
- **Unique index:** the fields in `key` must have one in the database, which is checked at the start. The lock does not
  stop the application, which could add the same document at the same time.
- The documents of all the seeds are validated before any is written. If MongoDB rejects some, the others stay, and
  repeating the command continues.

## Proposed changes, to approve

They answer the second audit of the pull request #29. None is implemented: the text above describes the code as it is.

### 1. The database says which environment it is

Today `--env dev` is only a word that someone types. With the URL of production in the variable, it adds the examples there.

```bash
odeem-migrations environment dev   # once for each database; it is recorded in it
odeem-migrations seed              # runs the seeds for everywhere and those for dev
```

- `seed` reads the record, so nobody has to repeat the environment, or can get it wrong.
- `--env` remains only as a check: if it is not the recorded one, nothing runs.
- A database without a record only gets the seeds for everywhere. Asking for another one fails and says how to record it.
- Changing a record needs `--replace`. A copy of production restored for development still says `production` until then, which
  is the safe side.
- It costs one read for each run.

### 2. Everywhere has to be written

`environments = []` means everywhere today, so forgetting to fill it in sends examples to production. An empty list, or none,
would become an error, and `environments = ["*"]` would mean everywhere.

### 3. Choose which fields are updated

`update=True` writes again every field that the seed gives. In an account, that would bring back the first password after
someone changed it.

```python
Seed(Role, roles, update=[Role.name])   # only the name; the rest is given only when it is added
```

- `update=True` remains, but fails if a document gives an `Internal()` field, such as `password_hash`: it has to be named.
- Rotating a secret is not the work of a seed. The guide would show how to create an account from an environment variable, and
  to rotate it in the application.

### 4. Seeds that run once

A seed adds what is missing, so it also brings back what someone deleted on purpose, such as the first administrator.

```python
once = True   # in the file
```

- When the group ends, it is recorded in the database and does not run there again. If it stops halfway, it does.
- Without `once`, nothing changes: the seed keeps ensuring that the data is there.
- Recording every seed is still ruled out, for the reason given in "Alternatives".

### 5. Your own code needs confirmation

`--confirm` protects from `DropField` and `DropIndex`, but a `Run` can delete anything and an `Update` can overwrite a value that is
not kept anywhere.

- `Run` would need `--confirm`, unless it says `destructive=False`. The package cannot know what it does.
- `Update` and `Transform` would accept `destructive=True`. Asking always would turn the confirmation into a habit, because
  changing values is what they are for.

### Decisions to approve

| | Question | Proposal |
| --- | --- | --- |
| 1 | Does the database record its environment? | Yes |
| 2 | Must "everywhere" be explicit? | Yes, with `["*"]` |
| 3 | Can a seed name the fields that it updates? | Yes, and `Internal()` ones always have to be named |
| 4 | Are there seeds that run only once? | Yes, if the file says so |
| 5 | Does `Run` need confirmation? | Yes, unless it says that it deletes nothing |

All of them change how a file is written, so it is better to decide before publishing the first version. Limits of time and
size for each step wait for the shared policy of #55, and what an error may show from Python, for #56.

## Alternatives

- **An ordered list in the code:** it was the first version, and Uriel rejected it. It forced applying everything in order
  and writing a script.
- **Storing the last position:** if the process dies between writing a batch and storing it, the batch is repeated.
- **Applying what was generated without reviewing it:** a rename, and a deletion with an addition, look the same when
  models are compared.
- **Seeds as one more migration step:** they would run only once, in every environment, and an old migration would depend
  on the current models.
- **Storing which seeds were run:** it would not say whether the data is still there. The database is checked instead.
- **Migrating when reading:** each read would pay the cost, and filters and indexes would not see the new value.

## Performance

50,000 documents of 1 KB on a local MongoDB 8, median of 3 repetitions:

| Case | Seconds |
| --- | --- |
| PyMongo's `update_many` | 0.53 |
| `Update` | 0.58 |
| PyMongo's `find` + `bulk_write`, checking nothing | 1.51 |
| `Transform` | 2.83 |
| `check`, reading and validating everything | 0.47 |

- `Transform` costs 1.9 times more. Almost all of it is the condition that avoids overwriting a simultaneous change:
  MongoDB goes from about 28 to 52 µs per document.
- A seed of 10,000 documents takes 0.14 s to add them, against 0.03 s for `insert_many` without validating, and 0.10 s when
  they already exist. Updating them all takes 0.74 s from MongoDB 8, and 12.8 s on MongoDB 6, where `save_many()` sends
  them one by one.
- Counting again at the end is not noticeable either: `Update` takes 0.43 s, against 0.40 without it.
- Raising the revision is not noticeable: 0.51 s in `Update` with and without it, and 3.06 against 2.98 in `Transform`.
- With nothing pending, `migrate()` is a single read: 0.4 ms.
- Whoever does not install the package pays nothing: the core does not change.

## Consequences

- `models.json` is kept in the repository. If two branches change models, Git may ask to resolve it.
- New constraints, such as a maximum length, do not appear in the draft. `check` detects them.
- `AddField`, `Rename` and `DropField` do not go into lists: `Transform` is used there.
- What the old code writes afterwards is not migrated. `check` shows it.
- A migration does not know the models: it only raises `Revision()` if it is given the field. It never changes
  `UpdatedAt()`.
- With several models in one collection ([its design doc](inheritance.md)), `check` validates each document with the model
  of its kind, and the draft limits the steps to the kinds that change. Each `Seed` is of a single kind.
- `odeem` 0.1.0a3 is needed, which brings `Kind()` and `save_many()`.
- Removing a document from a seed does not delete it from the database.
