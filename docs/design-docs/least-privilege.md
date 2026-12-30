---
title: Privileges of MongoDB and least privilege
description: "Declare what a program does with each model, write its MongoDB role and compare it with the real one"
author: Claude, for Uriel
created: 2026-12-30
updated: 2026-12-30
status: In Review
tags:
  - security
---

# Privileges of MongoDB and least privilege

- Waiting for Uriel. No code is written until it is approved
- Date: 2026-12-30
- Evidence: [AUTHORIZATION.md](../research/AUTHORIZATION.md), measured on MongoDB 6 and 8 with access control

## Problem

It is common to connect an application with `readWrite`, or as an administrator, because writing the exact role is
guesswork:

- One must know which MongoDB actions each operation of the ODM uses. The manual is not exact, and some are only needed when
  something fails: `save()` reads the document if the update did not find it.
- If an action is missing, it is discovered in production, when that path runs.
- If there are too many, nobody finds out. An error or a leaked credential then reaches every collection.

## Goals

- Say, without a connection, which MongoDB privileges a program needs.
- Write the role for a person to review and apply.
- Compare it with the user of a connection: what is **missing** and what is **left over**.
- Add no cost to any read or write.

## Not goals

- Deciding what each end user or tenant may see. It still belongs to the application, as `docs/REFERENCE.md` says.
- Creating roles or users, or handling credentials.
- Choosing the identity of each operation automatically.
- Checking permissions before each operation. MongoDB does it.
- Limiting fields. A MongoDB role does not reach them.

## Proposal

### Phase 1: say it in the guide

A page, `docs/guide/privileges.md`, with:

- the table of what each operation needs, checked by a test that runs each one with exactly that role;
- how to give each process its own identity, with a context for each;
- what a minimal role does not protect.

It adds no API.

### Phase 2: a separate package, `odeem-access`

The core does not import it and does not change.

```python
# shop/access.py
from odeem_access import Access

api = Access("shop_api", {Order: ["read", "insert", "update"], Product: ["read"]})
reports = Access("shop_reports", {Order: ["read"]})
```

**The declaration** is data. It does no IO and needs no context. It uses four words, not the names of MongoDB:

| Word | Allows | MongoDB actions |
| --- | --- | --- |
| `read` | Every `find()`, and `load_refs()` | `find` |
| `insert` | `insert()`, `insert_many()` | `insert` |
| `update` | `update()`, `save()`, `save_many()`, `replace()` | `find`, `update` |
| `delete` | `delete()` | `remove` |

`update` includes `find` for two reasons: `save()` needs it to explain a conflict, and without it stored values can be
guessed anyway from the number of matched documents.

An embedded model or an unknown word raises an error. Models that share a collection share its privileges: the role
contains the union, and the report names all the models of that collection.

**The role** is written, never applied:

```bash
odeem-access role shop.access:api --database shop                 # createRole(), for mongosh
odeem-access role shop.access:api --database shop --format atlas  # atlas customDbRoles create ...
```

Atlas undoes the roles that are not created with its tools, and creating them would need an administrator's credentials in
the program.

**The comparison** asks MongoDB once, with `connectionStatus`:

```python
report = await api.check(using=db)
report.missing    # declared, and the user may not do it
report.excess     # the user may do it, and it is not declared
report.verified   # False if the server does not say
```

| Situation | Result |
| --- | --- |
| The user can do exactly what is declared | `missing` and `excess` empty |
| It connects with `readWrite` or as administrator | `excess` lists what is left over, by database and collection |
| MongoDB runs without access control | `verified` is false: there is nothing to compare |
| The server does not have the command | `verified` is false, with the reason |

Unknown is never taken as good. The report does not raise by itself: whoever wants to stop the startup, or a deployment,
does so with `missing`. `odeem-access check` does it from the terminal, with `--strict` to fail also with `excess`.

The report is a photograph. The role can change later, so it is not kept to decide anything.

### Phase 3, only if phase 2 is used: finding what the declaration lacks

A PyMongo listener for the tests, which notes the commands that ran and reports the ones that are not declared. It is not
used to write the role: what did not run in the tests would be missing.

```mermaid
flowchart LR
    M[Models] --> D[Access: declared use]
    D -->|without a connection| R[Role for mongosh or Atlas]
    R -->|a person applies it| S[(MongoDB)]
    S -->|connectionStatus| C[Missing and excess]
    D --> C
```

## Rules it must keep

- A MongoDB action that an operation may need, also when it fails, is in the table. A new operation cannot be merged without
  its row and its test.
- `compile()`, the operations and the context do not know that this package exists.
- Messages and reports name models, collections and actions. Never credentials or values.
- The documentation does not present this as security for end users.

## Performance

| Path | Added cost |
| --- | --- |
| Reads and writes | None: no code runs there |
| `check()` | One command: 0.6 ms with one privilege, 1.1 ms with 200 collections, on a local server |
| Writing the role | No connection |

## Alternatives

| Alternative | Why not |
| --- | --- |
| Do nothing | Reasonable. MongoDB already rejects what the role does not allow. Phase 1 costs little more and answers most of the need |
| Put it in the core | Few will use it, and the core would have to grow for them |
| Deduce the use from the code | Python is too dynamic; it would be wrong without saying so |
| Deduce it from what ran | It lacks what did not run. It is left as help, in phase 3 |
| A check before each operation | It repeats MongoDB's, and with an answer that may be old |
| Choose the identity per operation | It breaks transactions, multiplies connections, and the process holds every credential anyway |
| Policies per user, document or field | MongoDB has no second barrier: a forgotten path is a silent leak. Parse Server had one in 2026 |
| A view per contract, to limit fields on the server | It works and MongoDB enforces it, but a view is read-only and must be created and maintained. It would be another design |

## How it would be tested

- Each row of the table, with a user that has exactly those actions, and again without each one of them.
- The comparison against built-in roles, a server without access control and one that does not have the command.
- It needs a MongoDB with access control in CI. Changing `.github/workflows/` is for a maintainer.

## Consequences

- `docs/REFERENCE.md` leaves out "general authorization and RBAC". This does not decide who may do what, but it does write
  roles, so approving phase 2 means clarifying that line.
- Upsert and aggregations, which are still in design, will add rows. It is better to write phase 2 after them.
- One more package to version and maintain.

## Related, and outside this design

When MongoDB rejects a read, its message repeats the filter **with its values**, and Odeem lets it through. It is the
driver's error, like that of a repeated key. If those values must not reach the logs, it deserves its own issue, for all
the errors of the driver.

## To decide

1. **How far?** Recommended: phase 1 now, and phase 2 after upsert and aggregations. The value of phase 2 is real but not
   urgent, and nobody has asked for it yet.
2. **Is this what the name meant?** If it was permissions per user or tenant inside the application, the recommendation is
   not to do it, for the reasons in the research.
3. **Does `update` include `find`?** Recommended: yes.
4. **Name of the package:** `odeem-access`. Nobody used it on PyPI on 2026-12-30.
