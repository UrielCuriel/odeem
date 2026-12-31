---
title: Native Authorization Awareness & Least-Privilege Execution
description: "A context per identity, what each one is expected to do, and a comparison with what MongoDB allows"
author: Claude, for Uriel
created: 2026-12-30
updated: 2026-12-31
status: In Review
tags:
  - security
  - context
---

# Native Authorization Awareness & Least-Privilege Execution

- Architecture and limits proposed by Uriel (2026-12-31). The design is waiting for his approval; no code is written until
  then
- Evidence: [AUTHORIZATION.md](../research/AUTHORIZATION.md), measured on MongoDB 6 and 8 with access control

## Problem

An application authenticates its user, checks the permissions in its business logic, and asks the ODM to run the
operation. MongoDB trusts the credentials of the application, which can usually do much more than that operation needs. If
the business logic fails, nothing behind it can stop the operation.

MongoDB already has that barrier: privileges by action, database and collection. ODMs do not help to use it:

- With one connection for everything, every path has the permissions of the most demanding one.
- An ODM that creates indexes or collections when it starts needs more permissions than serving requests does.
- Nobody notices an excess of permissions, because everything works.

## Goals

- Run each responsibility of an application with its own identity: requests, reports, audit, indexes and migrations.
- Say, next to the models and without credentials, what each identity is expected to do.
- Show where that differs from what MongoDB really allows.
- Prove in the tests that the server itself rejects what is not allowed.

## Not goals

- **Defining, creating, changing, suggesting or replacing roles and users.** That belongs to MongoDB and to whoever
  administers it. Odeem only reads what the current connection may do.
- Authenticating people, or deciding what each end user or tenant may see.
- Limiting fields or documents. MongoDB roles do not reach them.
- Choosing an identity automatically.

## Architecture

```mermaid
flowchart TD
    A[Application or FastAPI<br/>who the person is, and business rules] --> B{Which context<br/>the code activates}
    B --> C[runtime<br/>its client and pool]
    B --> D[reporting<br/>its client and pool]
    B --> E[audit<br/>its client and pool]
    C --> M[(MongoDB<br/>its own access control:<br/>the last barrier)]
    D --> M
    E --> M
```

Each identity is an `OdeemContext` with its own client, which is created once and reused. There is no connection per
request. This agrees with [ADR-0005](../adr/0005-execution-context.md): the target is still resolved when the operation
runs, and models still know nothing about connections.

### 1. A context per identity

```python
runtime = OdeemContext(AsyncMongoClient(RUNTIME_URI)["shop"], access=RUNTIME)
reporting = OdeemContext(AsyncMongoClient(REPORTING_URI)["shop"], access=REPORTING)

async with reporting:
    orders = await Order.find().to_list()
```

If something inside that block tries to delete, MongoDB rejects it, even if Odeem or the application is wrong.

The context is an object, not a name as in `odeem.context("reporting")`. With a name there would be a global registry, and
a text that comes from a request could end up choosing the credentials. With an object that cannot happen by accident, and
the type checker finds the mistakes. In FastAPI it already fits: `APIRouter(dependencies=[activate(reporting)])`.

### 2. What each identity is expected to do

```python
# shop/access.py: no credentials and no connection. Any process can import it.
RUNTIME = Access("runtime", {
    Product: {"read", "insert", "update"},
    AuditLog: {"read", "insert"},
    Report: {"read"},
    Payment: {"read", "insert", "update"},
})
REPORTING = Access("reporting", {Product: {"read"}, Report: {"read"}, Payment: {"read"}})
```

| Word | Operations | MongoDB actions it needs |
| --- | --- | --- |
| `read` | Every `find()`, and `load_refs()` | `find` |
| `insert` | `insert()`, `insert_many()` | `insert` |
| `update` | `update()`, `save()`, `save_many()`, `replace()` | `find`, `update` |
| `delete` | `delete()` | `remove` |

`update` needs `find` because `replace()` reads, and `save()` reads the document to explain why it could not write.

A model can also say what **no** identity does with it, because it is part of what it is:

```python
class AuditLog(Model, collection="audit_log", operations={"read", "insert"}):
    ...
```

This is an expectation, **not a permission**. It has two uses:

- **To fail early and clearly.** An operation that is not declared raises `UndeclaredOperationError`, with the model, the
  operation and the name of the identity, before it reaches MongoDB. It also works on a developer's machine, where MongoDB
  usually has no access control and would accept everything.
- **To compare it** with what the server allows (section 3).

It never allows anything. If something is declared and MongoDB rejects it, it is rejected. A context without `access` works
as it does today. In one with `access`, a model that is not in it cannot be used.

Rejections by the server become `UnauthorizedError`, a different error, so that a test can tell who refused. Today they
arrive as the driver's error, and in reads its message repeats the filter with its values. The new one does not.

### 3. Comparing with what MongoDB really allows

```python
report = await inspect_access(runtime)
```

It only reads, once, with `connectionStatus` and `showPrivileges`. Like `inspect_indexes()`, it describes and does not
correct:

| Finding | Meaning |
| --- | --- |
| `missing` | Declared, and MongoDB does not allow it |
| `excess` | Allowed and not declared, by database and collection |
| `indirect` | Allows by another way what is not declared. With `createIndex`, a TTL index empties a collection without `remove` |
| `administrative` | It can administer users or roles, or do anything |
| `unauthenticated` | The connection has no user. Either MongoDB has no access control, or credentials are missing |
| `unverified` | The server does not answer the question, so nothing is known |

Odeem does not know whether it is in production, so it does not decide what is serious. The application does, for example
by refusing to start if there is `administrative` or `missing`. The report is a photograph: permissions can change later,
so nothing uses it to allow or refuse an operation. `unverified` is never taken as good.

### 4. Infrastructure apart from execution

| Context | Responsibility | What it needs beyond the table above |
| --- | --- | --- |
| Runtime | Requests | Nothing |
| Reporting | Queries that only read | Nothing |
| Audit | Recording events | Nothing |
| Indexes | `inspect_indexes()`, `create_indexes()` | `listIndexes` and `createIndex` on the collection, and `listCollections` on the database |
| Migrations | `migrate()` | `find`, `insert` and `update` on its history and lock, and what each step does |

Odeem already helps here: nothing runs when it starts, so the process that serves requests needs neither the permissions
nor the credentials of the last two rows. The guide will show one process for each, with only its own variable for the
connection.

**Audit has two forms, and one must be chosen:**

| Form | Gives | Loses |
| --- | --- | --- |
| Runtime may only insert in the log | The change and its record are written in one transaction, and the log cannot be altered | Runtime can add false records |
| Audit has its own identity | Runtime cannot even write in the log | They cannot be in one transaction: a change can be left without its record |

The first is recommended in general. Both were considered because MongoDB does not let two identities share a transaction.

## Invariants

| Invariant | How it is kept |
| --- | --- |
| A failed operation is never repeated with a more privileged identity | There is no mechanism to do it, and `UnauthorizedError` is not retried |
| The identity never changes inside a transaction | It already raises `TransactionError` |
| An operation never uses an identity other than the active one | It already raises `ContextMismatchError` with another `using=` |
| Data from a request never chooses the credentials | Contexts are objects. Neither Odeem nor its adapters accept the name of one |
| Contracts are not presented as a security boundary | The guide says it: they give shape to data, and MongoDB does not know them |
| Administrative connections are not kept where they are not needed | `Access` has no credentials, so declaring an identity does not require being able to use it |
| Odeem does not write roles | It has no function that creates, changes or prints one |

## What it does not protect

- **From whoever controls the process.** They have all the credentials that it has. That is why each responsibility should
  have its own process, and not only its own context.
- **Between end users or tenants.** Inside a collection, MongoDB does not know whose each document is. Rules like that still
  belong to the application. A database per tenant with its own user does separate them.
- **Fields.** A read-only view with its own permissions can hide them, and Odeem can already read one with a model. It
  separates programs, not people.
- **Models that share a collection,** with `Kind()`. MongoDB cannot tell them apart. The early error does; the report
  says so.

## Performance

| Path | Cost |
| --- | --- |
| An operation without `access` | One comparison with `None`: 9 ns, measured apart |
| An operation with `access` | One lookup in a set prepared beforehand: 42 ns. Reading one document takes about 800,000 ns |
| `inspect_access()` | One command, 0.6 to 1.1 ms on a local server, only when it is called |
| One more identity in the same process | Its pool. An idle client held 3 connections |

It does not make anything faster. The pull request with the code must measure reads and writes before and after.

## How it is tested

Tests with access control are part of the feature, not an addition:

1. MongoDB runs with authentication, and the tests create the users and roles they need, as an administrator would.
2. Every operation of the table runs with exactly the actions it needs, and again without each one of them.
3. What an identity may not do is tried **directly with PyMongo**, and the server must reject it. A test that only sees
   `UndeclaredOperationError` proves nothing about MongoDB.
4. The log cannot be changed, deleted, renamed, dropped, overwritten with `$merge` or expired with an index.
5. Tasks with different identities at the same time do not mix.

A prototype of 1, 3, 4 and 5 passes on MongoDB 6 and 8
([`identities.py`](../../research/authorization/identities.py)). CI needs one more MongoDB, with access control; changing
the workflow is part of what is approved here.

## Alternatives

| Alternative | Why not |
| --- | --- |
| Contexts by name, `odeem.context("reporting")` | A global registry, no type checking, and a text can choose credentials |
| Choosing the identity from the operation: reads with one, writes with another | It breaks transactions and reading what was just written, and the block no longer says what it can do |
| Only documenting several contexts | It works today and is most of the protection. It lacks the early error and seeing the excess |
| Only the check inside the process | A failure of Odeem, or using PyMongo, avoids it. It would be security by convention |
| Writing the roles from the declaration | It is MongoDB's responsibility (Uriel, 2026-12-31) |
| A separate package | It would depend on the inside of every operation. It adds no dependency, and who does not use it pays nothing |

## Phases

1. **Identities and tests:** MongoDB with access control in the tests and in CI, `UnauthorizedError`, and a guide page with a
   context per responsibility.
2. **Declaration:** `Access`, `access=` in the context, `operations=` in the model and `UndeclaredOperationError`.
3. **Comparison:** `inspect_access()`.

Each one is useful without the next. Upsert and aggregations, still in design, must add their row to the table: an upsert
also inserts, and a stage can read or write another collection.

## To decide

1. **Contexts as objects instead of names?** Recommended: objects.
2. **Should an undeclared operation fail before reaching MongoDB?** Recommended: yes, as an early warning and never as the
   barrier.
3. **Should a model be able to limit its own operations, besides the context?** Recommended: yes, for cases such as an audit
   log. If not, `operations=` is removed and nothing else changes.
4. **Is `UnauthorizedError` acceptable as an incompatible change?** Whoever catches `OperationFailure` for this must change
   it. Recommended: yes, while the version is alpha.
