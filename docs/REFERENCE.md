---
title: "Odeem: Project Reference"
version: 0.4.0-draft
date: 2026-12-24
status: Draft
language: en
license_intent: Apache-2.0
---

# Odeem

> **One model. Many forms.**
>
> The metadata-first ODM for modern Python.

Odeem is an object-document mapping library for MongoDB, designed from scratch for modern Python. Its purpose is to improve the developer experience through declarative models, public metadata, explicit queries and contracts derived from a single semantic definition.

This document sets the project's identity, scope and commitments. The [Design Document](DESIGN.md) develops the architecture; [RESEARCH.md](RESEARCH.md) sets the tests that come first. Both documents share the baseline 0.4.0-draft; later revisions may move independently and do not correspond to package versions. Both are living documents: they describe a design intent, not a library already published or an implemented API.

## 1. Identity

| Property | Definition |
| --- | --- |
| Name | Odeem |
| Pronunciation | O-deem; inspired by how ODM is pronounced, with a nod to Odin. |
| Nature | An OSS library, not a platform. |
| Audience | Python developers who work with MongoDB and value safety, readability and ergonomics. |
| Minimum Python | 3.14. |
| Initial database | MongoDB. |
| Main dependencies | Pydantic v2 and PyMongo; exact versions to be validated. |
| Intended license | Apache License 2.0. |
| Technical direction | Python-first, metadata-first, contract-first, explicit-first. |

The proposed distribution name and import namespace are `odeem`. Their availability as a trademark and in package indexes must be checked before publishing.

## 2. The problem

Storing and exposing data usually requires several representations of the same entity: documents, creation models, partial updates, responses, projections, BSON schemas and query interfaces. That these representations differ is right; that they must repeat their types, constraints and field names by hand is not.

Other recurring problems are:

- Metadata that is only known after connecting the application to the database.
- Incompatibilities when switching between high-level queries and driver operations.
- APIs that look typed but accept nonexistent fields or incompatible values without a warning.
- Accidental full replacements, silently discarded updates and inconsistent write rules.
- Dependence on global state per model, and references that load implicitly.
- Declared indexes that do not match the existing ones.
- Tests that need a database even to check validation or the compilation of a query.

Odeem does not start from the premise that every problem is solved with more abstractions. Its proposal is that the essential abstractions be inspectable, coherent and small.

## 3. Vision

**Define an entity once, declare its different representations explicitly, and use the same semantic knowledge in every compatible operation.**

An entity can define identity, types, stored names, constraints, references, write rules and internal fields. Derived contracts choose what information is available at each boundary; field definitions do not need to be copied.

The source of truth is the domain declaration and its explicit contracts, not the BSON collection, the HTTP documentation or generated code. The metadata engine turns those declarations into inspectable descriptors. The infrastructure decides how to execute them, without rebuilding the semantics from strings and dictionaries.

A single definition does not mean a single class for every purpose. An input password and its stored hash are different concepts. An authorization policy or a business operation is not deduced from a list of fields.

## 4. Fundamental principles

| Principle | Commitment |
| --- | --- |
| Metadata-first | Metadata is a public, documented API, independent of the connection. |
| Domain-first | Models and contracts must not depend on a web framework or on a running MongoDB instance. |
| Python-first | The normal flow is to write Python, import and run. There is no mandatory compilation or code generation. |
| Contract-first | Read and write boundaries are declared explicitly, with positive selection of fields. |
| Type-aware | Use static typing where it is reliable, and runtime validation where inference is not possible. The limits are documented. |
| Explicit over implicit | Activating the execution context is explicit; resolving it inside the active scope is Odeem's responsibility. References, transactions and replacements are deliberate. |
| Safe by default | Reject contradictory writes, and do not hide failures, transactional degradation or schema inconsistencies. |
| Composable | The metadata engine is reusable; integrations consume public interfaces. |
| Progressive abstraction | The escape to PyMongo exists, with explicit limits on the guarantees. |
| Performance by evidence | Measure before optimizing. Pure Python is the initial implementation. |
| Open source | A permissive license, public technical decisions and outside participation through review. |

Developer experience is judged by how much knowledge the developer has to keep in mind, how predictable the behavior is and how clear the errors are, not by the number of features included.

## 5. What Odeem is and is not

### Core

- Pydantic models and public metadata of fields, types, aliases, references and indexes.
- Derived contracts and projections, independent of HTTP.
- Bounded execution contexts, managed internally by Odeem, isolated between tasks and compatible with several databases. No mandatory registration or binding per model.
- Queries, sorting, projection and updates that compile without a connection.
- BSON encoding, asynchronous CRUD, sessions and concurrency control.
- References by identity, without implicit resolution.
- Declaration, inspection and comparison of indexes.
- Specific errors and inspectable commands.
- Testing tools for compilation and for a real MongoDB.

### Independent extensions, later and optional

- External filters and a thin adapter for FastAPI.
- Tools for schema evolution and migrations.
- A task queue stored with the data ([design doc](design-docs/tasks.md)), also
  [periodically](design-docs/periodic-tasks.md).
- Generation of stubs or code to complement static analysis.
- Additional support for aggregations, relations and other proven use cases.

### Out of scope

- A web framework, or a universal generator of APIs or admin panels.
- Identity, authentication, general authorization and RBAC.
- An MCP server, BI, notebooks and workflows.
- A task queue of its own in the core. It is an extension, `odeem-tasks`.
- Abstracting several engines as an initial goal.
- Identical compatibility with other ODMs.
- A mandatory compiler or a mandatory native core.

## 6. Desired developer experience

The following examples are API sketches, not code that can be imported today. The exact names, the ergonomics of the typed selector and the signatures are decisions subject to the prototype described in DESIGN.md.

### A reusable definition

```python
from datetime import datetime
from typing import Annotated
from pydantic import EmailStr
from odeem import (
    Attr, Model, Contract, Id, Generated, UniqueIndex,
    Internal, CreatedAt, UpdatedAt,
)

class User(Model):
    id: Attr[Annotated[Id, Generated()]]
    name: Attr[str]
    email: Attr[Annotated[EmailStr, UniqueIndex()]]
    password_hash: Attr[Annotated[str, Internal()]]
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]
```

The main candidate form for static boundaries is a declared class that Odeem checks against the model. It repeats the selection and the annotations that static analysis requires, but not compatible constraints, aliases or validators.

```python
class UserCreate(Contract[User]):
    name: str
    email: EmailStr

class UserPublic(Contract[User]):
    id: Id
    name: str
    email: EmailStr
    created_at: datetime

# Dynamic form: runtime validation, static inference not guaranteed.
UserPatch = User.contract(include=("name", "email"), partial=True)
```

The stored state keeps the required identity and dates. A creation contract excludes managed values; the insert returns a complete, validated entity. Additional mandatory business data, such as a hash, is supplied through an action or an explicit internal contract, and is not made up. The details of `Contract[T]` and of materialization will be tested in P0.

The assignment of identity, generated fields and any business transformation still have an explicit owner. External contracts must reject undeclared fields, and never inherit new public properties automatically.

### Explicit query

```python
db = OdeemContext(client["example"])

query = User.find().where(User.email.eq("person@example.org"))
command = query.compile()  # needs no active context or connection

async with db:
    users = await query.to_list()
```

The model and the query do not keep the connection. Odeem resolves the active context when it runs a persistence operation; if there is none or it has expired, it rejects the operation before reaching the driver, except for the explicit managed alternative `await query.to_list(using=db)` when there is no scope. It cannot evade transactions or revive expired scopes.

### Execution context

**Models are defined, not initialized. The context belongs to execution, not the model.**

Models are defined without initializing a connection. There is no mandatory central registry and no step that binds each model by hand. Explicitly activating a scope with `async with db` is enough, and the choice of context inside the scope is ambient state bounded by task, not a global connection stored in the model.

```python
async with production:
    users = await User.find().to_list()

    async with development:
        other_users = await User.find().to_list()

    # The previous context is restored automatically.
    more_users = await User.find().to_list()
```

Activation does not create indexes or run migrations. Schema operations are deliberate and require an active context. Transactions are activated inside a context, without passing sessions by hand.

The implementation will use `ContextVar` and explicit control of each scope's validity; a variable having a value is not enough. Nested scopes are restored after errors or cancellation; child tasks may take part while their scope is valid and they do not improperly share a session. The application keeps control of the choice of database, authorization and resources.

## 7. Safety and coherence

- The model is not an authorization. An output contract limits the shape of the data; the application determines who can read it.
- Internal fields are not exposed through implicit selection, nor through later changes to the model.
- A partial update tells a missing field from a null value.
- Unique indexes and other constraints depend on their actually existing in MongoDB; declaring an index is not creating it.
- The engine does not promise relational referential integrity or exactly-once execution.
- Raw operations must not be confused with the guarantees of the compiled path.
- Errors must identify which operation and which field failed, without indiscriminately including secrets or sensitive values.

## 8. Compatibility policy

The project deliberately targets Python 3.14+ as a greenfield strategy: to put the modern language first and reduce historical maintenance, accepting lower initial adoption. It is not claimed to be technically impossible on earlier versions. A matrix of versions will be checked. Compatibility is promised only for supported and verified versions; automatic support for future versions of Python, Pydantic, PyMongo or MongoDB will not be assumed.

Use the public APIs of the dependencies; when the desired behavior cannot be had without a private or unstable interface, document the decision and evaluate alternatives. Keep a pure Python implementation as the functional reference. Native optimizations come only after comparative tests.

Public contracts (metadata, documented IR, context and operations) must have versioned compatibility rules. During 0.x, incompatible changes are announced in the changelog with a migration guide. When the API becomes stable, the deprecation and version policy is formalized.

## 9. Community and sustainability

A public repository is proposed, under Apache-2.0, with open documentation, reproducible examples, a changelog and public tracking of architecture decisions. Outside contributions are received through issues, discussions and pull requests, subject to scope, quality, review and compatible licenses.

No commercial platform is needed to sustain the goal of developer experience. Neither commercial support nor an SLA is guaranteed. Code of uncertain origin or ownership will not be reused; contributions must be original or authorized for the project's license. Name, dependencies, notices and license will be reviewed before publishing.

## 10. Success criterion

The first version is considered useful when a developer can:

1. Create and validate models without a connection.
2. Inspect metadata and share semantic rules between contracts, even if the necessary selections and annotations are repeated.
3. Run the same model in several context scopes, without manual registration and without contaminating tasks. Operations outside an active scope, and without a compatible explicit context, fail before reaching the driver.
4. Express readable queries and writes with precise diagnostics.
5. Test what will be sent to MongoDB before running it.
6. Run explicit partial updates and an atomic find-and-modify.
7. Get an acceptable developer experience without mandatory generation.

Diff, optimistic revision per instance, index inspection, advanced references and integrations stay on the later roadmap.

No universal static safety, performance improvement or release date will be claimed until there is evidence. The comparison of alternatives and the P0 spike with its Go/No-Go decision are prerequisites of the core; see [RESEARCH.md](RESEARCH.md).

## 11. Status

Decisions of direction: Python 3.14+, pure Python core, public metadata, contracts separate from identity and behavior, an execution context explicitly activated and resolved by Odeem, optional generation, openness to contributions and the scope of a library.

Field selector: `Attr[T]`, accepted in [ADR-0002](adr/0002-field-selector.md).

Pending decisions: static contracts, exact semantics of updates on instances, implementation and checks of the scopes' life cycle, integration API, supported versions of dependencies and MongoDB, validation of the name, and publication.

The technical specification and the acceptance cases are kept in [DESIGN.md](DESIGN.md).
