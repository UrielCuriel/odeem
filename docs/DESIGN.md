---
title: "Odeem: Technical Design Document"
id: ODEEM-DD-0001
version: 0.4.0-draft
date: 2026-12-24
status: Proposed
language: en
---

# Odeem: Technical Design Document

> One model. Many forms.

## 0. Status and how to read it

This document proposes the initial implementation of Odeem, an OSS library of persistence and contracts for MongoDB and modern Python. It complements [REFERENCE.md](REFERENCE.md), which defines purpose, principles and limits. Baseline 0.4.0-draft; the documents can move independently and are not package versions. [RESEARCH.md](RESEARCH.md) defines the research and the gate before P1.

Requirements expressed as **MUST** are acceptance criteria of the design; **SHOULD** marks a preference that can be revised with a reason; **MAY** marks an optional extension. The API examples are proposals, not implemented interfaces. Architecture decisions are recorded in ADRs and features in [design docs](design-docs/index.md); results from prototypes must come before signatures become stable.

## 1. Context and problem

Models for persistence, input, output and queries represent the same domain vocabulary from different boundaries. Duplicating types, aliases and constraints by hand creates divergence and raises the cost of maintenance. The use of strings and global state prevents the code, the static type checkers and the adapters from sharing enough information.

**Thesis:** a public metadata engine, independent of storage, can be the meeting point between Python declarations, contract validation and the compiler of MongoDB operations. The ODM does not need to control the application layer as well.

## 2. Goals and non-goals

### Goals

- G1. Keep a single semantic source for fields, types, constraints, aliases and references, with explicit usage contracts.
- G2. Keep instantiation, validation and introspection independent of the connection.
- G3. Provide queries and writes that compile, with verifiable use of static types and runtime checks.
- G4. Avoid global mutations, inadvertent writes and silent losses of guarantees.
- G5. Derive real Pydantic contracts without duplicating each field's definition and without mandatory generation.
- G6. Offer a controlled path to PyMongo's capabilities and to decoupled extensions.
- G7. Create a small, maintainable base, with acceptance tests on a real MongoDB.

### Non-goals

A web framework, endpoint generation, user administration, RBAC, admin interfaces, BI, MCP, built-in queues, a workflow engine, a multi-database ORM, replacing the MongoDB driver, automatic loading of related objects, a universal guarantee of static inference, and running schemas or migrations without approval.

## 3. Scope and platform

| Initial decision | Consequence |
| --- | --- |
| Python >=3.14 | Greenfield strategy: put the modern language first and limit historical maintenance, accepting lower initial adoption. It is not an absolute technical necessity; test versions before supporting them. |
| Pydantic v2 | Validation of models and contracts; use public APIs. |
| PyMongo | Transport, pools, sessions, transactions and BSON types. Async API initially. |
| uv workspace | Monorepo with a shared lockfile and independent distributions; uv is a development and publishing tool, not a runtime dependency. |
| Pure Python for the core | Simple distribution. Native accelerators block no feature. |
| Apache-2.0 (intended) | Permissive license and open contributions, after reviewing ownership, name and dependencies. |

The exact minimums of Pydantic, PyMongo and MongoDB, including support for transactions and topologies, will be fixed after a compatibility matrix. It is not assumed that every future version works.

## 4. Architecture

```mermaid
flowchart TD
    M["Python / Pydantic declarations"] --> R["Metadata resolver"]
    R --> D["ModelMeta / FieldMeta / ContractMeta"]
    D --> C["Contract deriver"]
    D --> B["BSON codec"]
    D --> F["Expressions and fields"]
    F --> I["Query and write IR"]
    C --> V["Input / output models"]
    I --> P["MongoDB compiler"]
    B --> P
    P --> X["Executor"]
    K["Active scope: ContextVar + validity"] --> X
    X --> DB["PyMongo / MongoDB"]
    D --> S["Index inspector"]
    D --> A["Optional adapters"]
    V --> A
    F --> A
```

### 4.1 Proposed logical organization

```text
odeem/
  pyproject.toml          # unpublishable workspace + shared tools
  uv.lock                 # resolution of the workspace, versioned
  .python-version         # agreed development version
  packages/
    odeem/                # only initial member; odeem distribution
      pyproject.toml
      README.md
      LICENSE
      src/odeem/
        core/             # metadata, models, types, errors, resolver
        contracts/        # projections and boundary models
        expressions/      # field references and AST/IR
        mongo/            # codec, compiler, context, executor
        schema/           # indexes and inspection of divergences
        testing/          # public testing utilities
      tests/
        unit/
        typing/
        integration/
        contracts/
  examples/
  docs/
    REFERENCE.md
    DESIGN.md
    adr/                   # architecture decisions
    design-docs/           # design of each feature
  .github/workflows/       # CI and release, when implemented
  LICENSE
  README.md
  CONTRIBUTING.md
```

This tree represents the target structure; it is not a list of files that already exist.

Start with one modular distribution; separate publishable packages only when consumers, contracts and maintenance justify it. HTTP adapters, migrations and generation will be optional and depend on the core; the core will never import them.

| Component | Input | Output / guarantee |
| --- | --- | --- |
| Resolver | Python classes | Immutable, inspectable descriptors |
| Contracts | Descriptor + explicit selection | Boundary validator/model, schema and projection |
| Expressions | Field references and values | Structured IR, not bound to a connection |
| Codec | Field, type and value | Coherent BSON representation |
| Compiler | IR + metadata | Mongo command with encoded parameters |
| OdeemContext | Database, options and active scope | Resolution at execution, isolation by task and session |
| Inspector | Declarations + MongoDB catalog | Plan of divergences, without changes |
| Adapter | Contracts + public IR | Integration that does not depend on private details |

### 4.2 Monorepo and uv workspace

**Decision:** use a single repository with uv workspaces. The root will be neither an installable nor a publishable distribution. Each publishable member will have its own `pyproject.toml`, `src/` layout, declared dependencies, distribution metadata, license and tests. The workspace will share a single `uv.lock`, versioned in Git.

```toml
# root pyproject.toml: proposal
[project]
name = "odeem-workspace"
version = "0.0.0"
requires-python = ">=3.14"
dependencies = []

[tool.uv]
package = false

[tool.uv.workspace]
members = ["packages/*"]

[dependency-groups]
dev = [
    "pytest",
    "pytest-asyncio",
    "ruff",
    "ty",
    "pyright",
    "mypy",
]
```

The versions of uv, its backend and the CI tools will be fixed when the repository is initialized. Configure a reproducible development version of Python; each member will keep its own `requires-python`, compatible with the intersection of the workspace. P0 starts with a single member, `packages/odeem`; do not create empty packages as a substitute for architectural boundaries.

| Proposed distribution | Import module | Scope | Milestone |
| --- | --- | --- | --- |
| `odeem` | `odeem` | Core, contracts, context and MongoDB | P0–P4 |
| `odeem-filters` | `odeem_filters` | External filters, without a framework ([design doc](design-docs/external-filters.md)) | P5 |
| `odeem-adapters` | `odeem_adapters` | One module and one extra per framework, such as `[fastapi]` ([design doc](design-docs/adapters.md)) | P5 |
| `odeem-migrations` | `odeem_migrations` | Data migrations, seeds and their command ([design doc](design-docs/migrations.md)) | P6 |
| `odeem-tasks` | `odeem_tasks` | Task queue and its worker ([design doc](design-docs/tasks.md)) | After P6 |
| `odeem-codegen` | `odeem_codegen` | Optional static generation | P6, conditional on P0 results |

Extensions depend on the core, not the other way round; cycles are forbidden. An extension can evolve and publish versions independently of the core, declaring the corresponding compatibility ranges. Their distribution names and availability on PyPI will be checked before publishing.

Internal dependencies will be resolved in development using `tool.uv.sources`. The distribution dependency MUST also appear in `project.dependencies` with its compatibility range; consumers outside uv will install from a standard index.

```toml
# packages/odeem-adapters/pyproject.toml
[project]
name = "odeem-adapters"
version = "0.1.0a1"
requires-python = ">=3.14"
dependencies = ["odeem>=0.1.0a1,<0.2"]

[project.optional-dependencies]
fastapi = ["fastapi>=0.118"]

[tool.uv.sources]
odeem = { workspace = true }
```

The ranges in the example are illustrative and must be validated before publishing the member. Do not depend on local paths or Git URLs as a requirement for public installation. The main package must install from a wheel/sdist with any compatible standard frontend; the consumer is not obliged to use uv.

Local development and CI (once the workspace is initialized):

```bash
uv sync --all-packages --locked
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ty check
uv run --locked pyright
uv run --locked mypy packages/odeem/src
```

Configure tests per member and the three P0 checks. Pyright is primary and blocking for static guarantees; ty and mypy are secondary compatibility, with visible results and no promise of equivalence. Adjust commands and negative fixtures in the spike. The lockfile fixes the resolution for development, not the dependency ranges that consumers receive. A dependency update must review the diff and run the compatibility matrix.

### 4.3 Building and distribution

For pure Python distributions, use `uv_build` as the preferred PEP 517 backend, declared with a compatible range in each `[build-system]`. Confirm the exact version and the packaging requirements during P0. If a future package needs native code or builds that uv_build does not cover, it may choose another backend through an ADR; this does not imply changing the workspace manager or making an accelerator mandatory.

Each publishable member must generate a standard wheel and sdist. For example, from the root of the repository:

```bash
uv build --package odeem --no-sources --out-dir dist/odeem
```

`--no-sources` checks that the build does not depend on local sources configured only for uv. It does not replace checking the runtime dependencies. Check the contents of the wheel and sdist, the metadata (name, version, license, requires-python, dependencies) and that it includes the `py.typed` marker if typing support according to PEP 561 is announced. In each member, declare and package the README and license with valid paths inside its own sdist; do not depend on files outside the publishable directory.

**Mandatory isolation:** a workspace shares an environment and can hide imports of other members' dependencies. To release a member, install its wheel in a clean environment without editable sources or development dependencies; repeat with the sdist, or with a wheel rebuilt from it. Run smoke tests of import, version, API and basic behavior. If an internal dependency is not yet available in the chosen index, explicitly install the candidate wheels in dependency order to test the set; do not publish an extension before its core range can be resolved. The core must not need FastAPI, extensions, generation or uv to run.

### 4.4 Versioning and release pipeline

- Versions per distribution through `project.version`, according to PEP 440; experimental releases identified as pre-releases, for example `0.1.0a1`. The documents are versioned independently of the packages.
- Tags per member (proposal: `odeem-v0.1.0a1`). Check that tag, version and member match. Do not publish on every push to main.
- CI for pull requests: locked sync, lint, typing, unit tests and MongoDB integration, dependency verification and build of the affected members (dependents included).
- Release: build artifacts only once from the tagged commit, keep wheels/sdists and check them in isolated environments; if every gate passes, publish only the verified artifacts of the authorized member.
- Publish the core first; publish extensions after their dependencies. Validate the flow initially on TestPyPI as far as possible, resolving dependencies from trusted indexes; verify the final installation from PyPI.
- Prefer Trusted Publishing through GitHub Actions OIDC to persistent tokens; configure the PyPI publisher and a GitHub release environment with approval when viable. Grant `id-token: write` only to the publishing job, and minimal permissions to the rest. The job does not publish code from untrusted PRs. Do not store credentials in the repository.
- Publishing follows explicit approval; do not activate the release workflow during the design review. Illustrative command in the authorized job: `uv publish dist/odeem/*.whl dist/odeem/*.tar.gz`. The artifacts must come from a clean directory of that member and that version.
- Publish a changelog and a link to the tag/commit. Do not overwrite published versions: correct with a new version and, if necessary, withdraw a version through the index's mechanisms.

This section defines the strategy; it does not confirm the availability of the name or the configuration of PyPI, workflows or dependencies. The initial publication requires a review of the documents, passing the gates and the maintainer's authorization.

## 5. Semantic model and metadata

### 5.1 Declaration

Models are normal Pydantic classes or thin subclasses of them. Building a complete model with the data its contract requires needs neither registering a collection nor connecting. Creation contracts exclude metadata managed by persistence; the stored instance defines its own requirements.

```python
from datetime import datetime
from typing import Annotated
from odeem import Attr, Model, Id, Generated, Internal, CreatedAt, default

class Note(Model):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[str]
    body: Attr[str]
    internal_tag: Attr[Annotated[str, Internal()]] = default("default")  # illustrative
    created_at: Attr[Annotated[datetime, CreatedAt()]]
```

The markers are conceptual examples; tell apart types, business constraints, value generation and persistence options. `Internal` excludes from external contracts; it is neither encryption nor permissions.

The collection configuration will be an immutable, typed value, not a nested Settings class. BSON identity, identifier generation and aliases are declared explicitly. Do not assume that every identifier is an ObjectId.

### 5.2 Descriptor

The descriptor MUST expose, at least:

- The model's identity and the logical name of its collection.
- Fields by Python name and BSON name, telling the HTTP alias apart if one is declared.
- Annotated type, nullability, presence requirement, default value/factory, constraints and extensible metadata.
- Paths of embedded documents and of sequence elements.
- Identity and relations, indexes and managed write rules.
- Internal classification of fields and known contracts.

A conceptual reference descriptor:

```python
@dataclass(frozen=True, slots=True)
class FieldMeta:
    name: str
    bson_name: str
    annotation: object
    required: bool
    nullable: bool
    markers: tuple[object, ...]
```

The example does not exhaust the attributes, nor does it assume that the annotation object is serializable. Python's internal descriptors may contain types and functions; when they are exported to JSON an explicit, versioned representation will be used, without secret values or arbitrary serialization of code.

The resolver uses Pydantic's public introspection and the annotation capabilities of Python 3.14. Forward references are resolved when the descriptors are completed; an explicit resolution or rebuild API allows diagnosing types not yet available without connecting to MongoDB. No registry of models per database is required. Annotations from untrusted user input are not evaluated. Detecting alias collisions and ambiguous relations is mandatory.

### 5.3 Metadata resolution, and no mandatory registry

There may be a cache of descriptors by class identity that stores no credentials, databases or connections. Metadata is resolved when a declaration is completed or inspected, and does no IO. No model is bound to a context by mutating the class.

Models do not require a prior list to access a collection. The executor resolves the descriptor of the query's model and the target using the active context. Unresolved forward references produce an actionable error before operating; explicit resolution is not confused with initializing persistence.

An optional utility MAY be provided to list models for inspection, conflict detection and index plans across several collections. It is neither a prerequisite of CRUD nor a global registry. Collections not cataloged beforehand are resolved with their declared name and the context's configuration; incompatible collisions that are detected must be diagnosed. Detecting every possible collision between models not yet used is not promised.

## 6. Contracts and projections

### 6.1 Semantics

A contract defines a boundary through positive selection. The candidate static API is a declared class, checked against the source model when the schema is built/completed. It repeats the fields and types that type checkers need, but reuses compatible constraints, aliases and validators from the descriptor.

```python
class NoteCreate(Contract[Note]):
    title: str
    body: str

class NoteSummary(Contract[Note]):
    id: Id
    title: str
    created_at: datetime

# Dynamic form: runtime validation.
NotePatch = Note.contract(include=("title", "body"), partial=True)
```

`Contract[T]` is a proposal to be verified in P0; the class must reject nonexistent fields, incompatible types or exposure of internal fields. An extension that is not persistent requires an explicit declaration. Do not assume that comparing annotations by object identity proves compatibility. A result of `Note.contract(...)` can be a valid Pydantic model at runtime, but guarantees neither a valid static annotation nor autocompletion; do not use it as the main form for typed endpoints. P0 must also solve declared partial contracts.

Class names and their identity must be stable; if two contracts have the same name in the same scope of schema identification and different shapes, report a conflict. In the first version, dynamic selections may use validated names; the typed selector will depend on the spike.

- Input contracts reject extra fields and do not allow changing the identity or managed fields, except with an explicit capability.
- A partial contract does not turn every field nullable. It tells apart omitted, explicit value and allowed null; exclude only the fields not provided when compiling writes.
- The output selects explicit fields, and does not enable new ones automatically when the model grows.
- Internal fields do not appear in external contracts, nor in nested selections or derived external serializations. A privileged internal projection, if introduced, will have a separate API.
- External or internal classification, and the query/response difference, are represented in the descriptor. A projection on MongoDB does not replace validating the output.
- A contract can add fields that are not persistent for a use case; transformation and authorization belong to the application.
- Do not copy model validators that depend on excluded fields. If an invariant cannot be validated with the available selection, require an explicit rule or validation of the complete entity in the right place.
- Custom validators with dependencies or effects are not translated automatically to BSON, JSON Schema or server operations.

The deriver will build real Pydantic models at runtime through public APIs, with explicit strategies for validation, serialization, defaults and constraints, and will test each category. Static code generation will always be a complement, not a prerequisite.

### 6.2 Later HTTP integration

An integration can offer derived models usable in a FastAPI endpoint without the core depending on FastAPI. An optional middleware or dependency will activate one scope per request using the context the application authorizes, and will keep it valid until the response or stream ends, cleanup included. Routes are not generated automatically, and access is not granted just because a contract exists. The application layer applies authentication, authorization and actions. Background jobs activate their own scope.

```python
@router.get("/{note_id}", response_model=NoteSummary)
async def get_note(note_id: str):
    note = await notes.get(note_id)
    return note
```

An indicative example: the adapter must show that OpenAPI, validation, projection and serialization have coherent semantics. Use contracts declared in static annotations. The lifespan manages resources, and does not by itself activate the context of the endpoints. Validate activation per request, streaming and cleanup.

Filters implemented in P5, in the `odeem-filters` package: [design doc](design-docs/external-filters.md). Adapters are in
`odeem-adapters`: [design doc](design-docs/adapters.md). The documentation for users is the docstrings and the
[guide](guide/README.md), whose examples the suite runs. There is no generator or website in this repository: the public
page will live in another one.

### 6.3 Life cycle of an entity

The stored entity has a required identity and dates. Do not introduce an incompatible sentinel or false nullability. A creation contract excludes managed values; the insert accepts a suitable contract or a validated complete entity, and returns the validated complete entity. An explicit factory can generate the id in the client; if it is materialized during persistence, the input contract does not require it. Timestamps have declared semantics of insert/creation and modification (UTC).

```python
async with db:
    note = await Note.insert(NoteCreate(title="Hello", body="Text"))
```

The example declares an illustrative default for internal_tag and assumes that the other mandatory fields are managed. Any mandatory business value without a default must be provided through an internal contract or an action. Validate the complete entity before writing when the values are available, and validate the materialized result from the server. Do not promise atomicity of a write plus a later read if there is none. P0 must check the form of creation; P2, its real persistence.

## 7. P0 spike: static typing and developer experience

The central problem is not building a class at runtime, but getting static type checkers to understand dynamically derived fields and projections without an exclusive plugin or mandatory generation.

Compare:

| Option | Advantage | Risk |
| --- | --- | --- |
| Dual-access descriptor on class/instance | `Note.title` as a field, the instance as str | Interaction with Pydantic and its type checkers |
| Namespace `Note.fields.title` | Separates the stored attribute from the expression | Inference of dynamic attributes |
| Function `fields(Note)` | Explicit, decoupled API | Needs a static solution to return concrete names |
| Projection with a declared class | Statically known result | Requires an additional declaration |
| Dynamic projection | Natural reuse at runtime | The static type may be generic or incomplete |
| Optional stubs or generated code | Exact, inspectable types | Synchronization and maintenance |

Use modern Python: generics with native syntax, `Protocol`, `Annotated`, `Self` and deferred annotation mechanisms where they add value. Do not resort to Pydantic's private APIs if a stable alternative exists. The prototype will compare explicit comparison methods and operators; `__eq__` by itself does not guarantee detectable type incompatibilities.

### Matrix of typing cases

- Existing and nonexistent fields.
- Compatible and incompatible values (int/str, nullable types and enum).
- Instance attributes against class references.
- Nested paths, lists, aliases and references.
- Typing of `find`, `find_one`, `set`, `select`, pagination and the absence of a result.
- Dynamic contract, static contract and structural projection.
- Use of fields across the wrong models.

Run positive and negative snippets with Pyright (main), mypy and ty (secondary compatibility); record version, configuration, expected errors, detected errors and limits. Secondary differences do not block if Pyright and the runtime meet the contract; document the real support explicitly. Do not use suppressions to simulate static support. Each positive case must pass in the set of supported checkers; the negative ones of the API declared type-safe must fail where that support is promised. Where the language does not allow reliable inference, use runtime validation and document it.

### P0 exit decision

**Resolved:** fields are declared with `Attr[T]`, and `Note.title` is the typed reference; see [ADR-0002](adr/0002-field-selector.md). What follows is the criterion it was evaluated with.

Test a declared descriptor integrated with Pydantic; contrast it with a typed namespace, `fields(Note)` and other mechanisms that do not duplicate definitions unnecessarily. If inferred projections are not obtained, use static declared contracts and dynamic runtime contracts. Codegen and stubs are optional. Do not depend on a future PEP.

**Go/No-Go:** run [RESEARCH.md](RESEARCH.md) before P1: a reproducible comparison with existing libraries, a selector with basic cases statically checkable in Pyright, declared contracts verifiable with Pydantic/FastAPI and a valid creation flow. Do not require generation, an exclusive plugin or private/unstable APIs, or duplicating every field by hand in another definition. If one of these conditions fails, do not start the core: change the design and repeat the spike, or abandon the independent ODM if an existing extension satisfies the cases with less complexity and maintenance. Documenting results is not the same as passing P0.

## 8. Expressions and intermediate representation (IR)

An expression represents paths and operations, not MongoDB dictionaries or Python booleans. Names are resolved against the descriptor:

```python
query = Note.find().where(Note.title.eq("Hello"))
query = query.sort(Note.created_at.desc()).limit(20)
command = query.compile()
```

The compiler interprets an IR of immutable, structured nodes:

```text
Find(model=Note,
     predicate=Equal(FieldPath("title"), Literal("Hello")),
     sort=[Descending(FieldPath("created_at"))],
     limit=20)
```

### Rules

- Paths valid for the model and operation; a Python alias is resolved to its BSON name only once. The active context's own restrictions are validated at execution.
- Values validated and encoded according to the field's type before they reach the driver.
- Operators with documented type compatibility and semantics.
- Explicit nodes for comparisons, logical composition, sorting, projection and write operators.
- Queries reusable without modifying their original IR. An expression is not evaluated by accident with `bool()`; combine through explicitly supported operators or methods.
- Deterministic compilation of the IR, without a server, an active scope or business operations. Defaults or timestamps that depend on time receive an explicit compilation parameter or use server operators; they are documented.
- The IR captures neither a context nor a session. It describes model, logical collection and operation; the physical target, the context's options and the session are resolved when execution begins. If a command must be inspected with concrete options or a concrete physical collection, these are supplied explicitly to the compilation without activating a connection. The command finally executed may differ from the logical plan because of those documented options.
- A public inspection API exposes prepared BSON or a representation of the command with secrets redacted. Inspecting a command does not run it.
- `explain()` asks the server for the real plan, and is distinct from `compile()`.
- Provide a deliberate, documented raw entry for operators the builder does not support; external input is never interpreted as that mode.

The core will initially support equality, comparison, membership, logic, sorting, projection and simple pagination. Extend operators with tests. Do not aim to type MongoDB's whole aggregation language in v0.1; offer explicit pipelines and a result model in later stages. Typed groups and pipelines with a result model are in their own [design doc](design-docs/aggregations.md).

## 9. Execution context, reading and references

### 9.1 Decision: context bound to execution

**The context belongs to execution, not to the model.** There is no mandatory initialization or binding per model; the library manages a task's active context internally. Activation is explicit, and resolving the target is ambient state bounded by task. For scripts and tests: `await query.to_list(using=db)` activates a managed scope if there is none; if there is one, it validates compatibility, and does not allow skipping a transaction or reviving an expired scope. There is no global model connection. A long-lived cursor/stream requires a managed scope held by the consumer.

```python
a = OdeemContext(client["db_a"])
b = OdeemContext(client["db_b"])

query = Note.find().where(Note.title.eq("A"))

async with a:
    left = await query.one_or_none()
    async with b:
        right = await query.one_or_none()
    # a is active again.
    again = await query.one_or_none()
```

The `async with` block activates the context; it does not create indexes, does not run migrations and does not automatically close a client supplied by the user. If Odeem creates a client, opening and closing that resource will have an explicit life cycle, distinct from activating a scope.

The same `OdeemContext` object MUST be able to be activated in independent tasks or nested scopes, even simultaneously. The activation token is not stored as a shared attribute of the context's configuration. The model's class and the query receive no database state.

### 9.2 Resolution and validity

Use `contextvars.ContextVar` from Python's standard library. Its value is a descriptor of the active scope (a frame) with the context, the identity of the activation, its validity state and, where applicable, session information. The context's configuration is separate from the frame each activation creates.

Conceptual internal scheme (not the final implementation):

```python
_active_scope: ContextVar[Scope | None] = ContextVar(
    "odeem.active_scope", default=None
)

def require_scope() -> Scope:
    scope = _active_scope.get()
    if scope is None:
        raise NoActiveContextError()
    if not scope.is_active:
        raise ExpiredContextError()
    return scope
```

Activating a context creates a new frame, and keeps its token in a structure belonging to that activation and task. On exit, the frame is invalidated, the policy for pending operations is applied and the previous value is restored in a finally block, even after an exception or cancellation. Python 3.14 allows using ContextVar tokens as context managers; the implementation can use that mechanism when it fits the asynchronous cycle.

| Operation | Active scope |
| --- | --- |
| Build/validate a model, metadata, derive contracts | No |
| Build a query/IR, compile a plan | No |
| Resolve the physical collection and run a query, insert, update, delete | Yes |
| Open/consume a cursor, real explain, count | Yes |
| Inspect/apply real indexes | Yes |
| Activate a transaction | Yes |

Resolve and check the context **when executing**, not when building. Without a valid scope, return a specific error before reaching the driver. Never choose a silent default database. An IR built in one scope and executed in another uses the execution scope, intentionally; nevertheless, a cursor or streaming result already started stays bound to its original frame and cannot be resumed from another scope.

Example of failure:

```python
query = Note.find().where(Note.title.eq("A"))
command = query.compile()  # valid outside a scope
await query.to_list()     # NoActiveContextError, without reaching the driver
```

### 9.3 Concurrency, resources and child tasks

- ContextVar isolates the active value between tasks; newly created asyncio tasks can inherit a copy of the current context, which contains references to the same objects. That inheritance does not extend the scope's lifetime.
- The invalidation of the frame must be observable by child tasks that inherited it. A deferred task that tries to operate after the block ends must receive `ExpiredContextError` even if it keeps a reference to the frame.
- Use structured concurrency inside the block. Exiting prevents new operations from starting, and coordinates draining or cancelling/diagnosing operations in progress and open cursors before releasing its own resources. A command already accepted by MongoDB cannot be undone by invalidating the scope: its result is handled according to the semantics of the operation and the driver.
- The frames of independent tasks do not invalidate each other. Leaving a nested block restores the previous one without altering its resources.
- Background jobs activate their own context. Crossing processes/threads does not implicitly inherit resources or authorization. Test gather, TaskGroup, cancellation, abandoned generators and early closing: do not leave a frame active in the caller from a suspended generator, or restore a token in another task. The lifespan manages resources, not the request scope; the error for a missing context must suggest activation per request or using=db.
- An active transactional session is bound to the scope and to its owning task. Reject concurrent access from other tasks, or a change to another context, while the transaction is active. Do not share a session by accident.
- The context is not an authorization; the application chooses which database, user or tenant it can activate.

The executor uses asynchronous PyMongo. Validity guarantees are also checked when opening/consuming cursors and running derived commands; the raw driver mode is distinct from the managed API.

### 9.4 Cardinalities and reading

Read cardinalities are declared (`one_or_none`, `one`, `to_list`); tell not found from multiple results where applicable. A projection must not materialize an invalid complete entity.

### References

```python
class Membership(Model):
    id: Attr[Annotated[Id, Generated()]]
    user: Attr[Ref[User]]
    role: Attr[str]
```

Implemented in P4: [design doc](design-docs/references.md).

`Ref[T]` stores only the compatible identifier of the referenced model (for example, ObjectId or string); not a DBRef by default. Loading is explicit, through a grouped query with `$in` or through a `$lookup` compatible with the topology and the context. References do not turn into objects of a different type depending on query options. An expanded view declares a different result contract.

Foreign keys and automatic cascades are not offered. A diagnostic tool may detect orphan references; it does not guarantee the absence of races. Typing identifiers per entity will be evaluated in P0 with a possible `Id[T]`; the first version can use a lightweight identity type and context validation if the advanced approach is not reliable.

## 10. Writes, concurrency and transactions

### 10.1 Compiling updates

```python
async with db:
    await (
        Note.update()
        .where(Note.id.eq(note_id))
        .set(Note.title, "New title")
        .set(Note.body, "New text")
        .one()
    )
```

Compatible operators are merged without losing fields. Contradictory combinations on the same path, or overlapping parent/child paths, are rejected, except for specific semantics that are expressly documented. An operation of single scope does not promise that the filter is unique: the contract must define the cardinality and the behavior when nothing matches. Bulk operations will be explicit.

Prioritize `$set`, `$unset`, `$inc`, `$addToSet`, `$pull` and verified variants. P2 includes find_one_and_update: a single atomic server command, with filter, update, sort/projection where applicable, explicit return of the previous or later state, and a defined absence of matches. Do not emulate it with find + update; test concurrent conditional claiming. The compiler preserves encoding, session and aliases. Pipelines and array filters are added only with specific validation and tests.

### 10.2 Persistence per instance

The default behavior, if `save()` is offered, MUST send only fields modified with respect to a valid read snapshot. Deleting a field and assigning null are different operations. Nested mutations and arrays follow a documented strategy; replacing a complete array can cause conflicts even if the outer fields are disjoint.

A creation must use an explicit insert with a suitable contract or a complete entity (section 6.3); an instance without a valid snapshot is not saved through a silent diff. Full replacement requires `replace()` or an equivalent operation. The initial scope can release explicit updates first, leaving deep tracking of instances for a later milestone.

Disjoint changes at the scale of a BSON path do not overwrite each other if the operator does not replace their ancestor. For writes on the same path, Odeem does not promise detection by default: a configurable optimistic revision compares the expected revision and increments it atomically. A version failure returns an explicit conflict; do not automatically retry business transformations. Revision and updates by filter follow a coherent contract.

Implemented in P3: [design doc](design-docs/saving-and-revision.md).

### 10.3 Managed values and events

Fields such as `created_at` and `updated_at` are materialized or updated in compiled paths that correspond to their semantics. Document insert, upsert, update, replace and bulk writes; incompatible paths must be rejected or announce limitations before running. Use a consistent policy of UTC and BSON precision.

Bulk writes: [design doc](design-docs/bulk-writes.md). Upserts: [design doc](design-docs/upsert.md).

Arbitrary hooks are not equated with declarative rules. A hook records which operations it covers and whether it runs per document or per command. Do not assume that a hook applied to an instance can run for each document of a bulk. The raw mode makes explicit that it does not automatically keep hooks, dates, revisions or validation of the complete document.

### 10.4 Session

```python
async with db:
    async with transaction():
        note = await Note.insert(NoteCreate(title="Draft", body="Text"))
        await Note.update().where(Note.id.eq(note.id)).set(Note.title, "Revised").one()
```

The proposed API uses a transactional scope bound to the active context's session. `transaction()` requires a valid scope; the executor obtains the session without inspecting signatures or injecting kwargs. Forbid reusing sessions of another context, running parallel operations with the same session, and nesting transactions without a supported policy (initially, reject new scopes and nested transactions during a transaction). A normal exit commits; an exception or cancellation aborts where applicable, releases the session and restores the context; undetermined commit results are explicit errors. If the server does not support the transaction, a clear error is returned; non-transactional writes are never run as a substitute. Do not retry arbitrary operations with external effects.

## 11. BSON encoding and escape hatch

A public codec encodes values through the field's metadata and documented rules: ObjectId, UTC dates, embedded models, lists, enums, aliases and additional declared types. JSON and BSON are different representations; a JSON serialization is not equivalent to a BSON encoding.

A deliberate way of running commands with PyMongo will be offered and, where viable, of reusing the context's encoding and session. Two levels will be distinguished:

1. **Compiled command or validated extension:** keeps the compiler's documented guarantees.
2. **Raw driver:** offers total access; the user takes on the invariants that are not applied. It is not promised that raw writes keep dates, revisions, model constraints or contracts.

The raw mode will not be directly reachable from HTTP filters, nor accept user documents without a validation policy.

## 12. Indexes and schema evolution

Each index has a name, ordered keys and relevant options (unique, partialFilterExpression, sparse, TTL, collation, etc., according to support). Detect identities and conflicts both by name and by keys/options; do not eliminate distinct declarations because they share keys. MongoDB may limit combinations; the inspector reports them instead of inventing compatibility.

Implemented in P4: [design doc](design-docs/indexes.md). The API is `Note.inspect_indexes()`.

The inspector produces a read-only plan: missing, equivalent, different, additional, conflicts and options that cannot be compared. Tell managed indexes from external ones. Do not automatically create, hide or delete indexes when importing, activating a context or running the first query. Real inspection and eventual application require an active scope.

```python
async with db:
    plan = await Note.inspect_indexes()
    # First version: inspection only; applying it later will be explicit.
```

Later, an explicit way to apply it may accept the reviewed plan, with confirmation for destructive operations and handling of errors from existing constraints. Data and schema migration will be designed outside the core: history per migration, dependencies, locking, dry-run and recovery. Inferring a rename or the meaning of a transformation is not reliable. Generated plans are reviewed before running.

Derived MongoDB validators represent only constraints that can be translated. Arbitrary Python validators, and those that depend on external services, are outside that contract. Declare the supported subset and diagnose any loss of semantics.

## 13. Security, privacy and limits

| Risk | Required control |
| --- | --- |
| Mass assignment | Positive selection, rejection of additional fields, blocking of identity and managed fields |
| Exposure of internal data | Specific external contracts, output validation and recursive resolution of internal fields |
| Operator injection | Structured AST and codec; do not run operators provided by the user as raw documents |
| Expensive filters | The external adapter limits operators, paths, depth, size and pagination; the context can define timeouts |
| Drift between count and list | Compile the same predicate for filtering, counting and pagination |
| Sensitive data in logs | Redaction by metadata, and messages with path/error code, not secret values or connection strings |
| Lost update | Safe merge, partial diff, explicit replace and optional revision |
| Isolation of contexts | Scope per activation and task; ContextVar; verified validity; no database state in classes; explicit session |
| Destructive indexes or schemas | Inspection without effects, reviewed and explicit execution |
| Escapes / extensions | Deliberate raw capability, documentation of the guarantees lost |

A data contract does not authenticate actors or grant permissions. Access rules, tenant scope, the product's security limits and per-object authorization belong to the application or to the adapter that declares them. Odeem must not present `Internal` as field-level encryption.

## 14. Testing and observability

### Layers

- **Unit:** metadata, models without a connection, URI/alias, contracts, AST, codec, merge of operators, snapshots of the command, and errors.
- **Typing:** fixtures of correct and incorrect code, run in CI with versioned type checkers and verified expectations.
- **Integration:** a real MongoDB in an ephemeral environment, an independent database per test, a topology suitable for sessions/transactions; compare commands and data invariants.
- **Contracts:** compare input and output shapes, Pydantic validation and published schema; tests of omission vs null, and exclusion of secrets in nested fields.
- **Compatibility:** supported matrix of Python, Pydantic, PyMongo, MongoDB and relevant operating systems.
- **Performance:** measure building metadata, compilation, codec, reads and bulk writes against direct PyMongo. Record the latency distribution, data size, hardware and configuration.

Do not implement an in-memory evaluation engine that passes itself off as MongoDB; test expressions by compilation, and integration with a real server. Transport doubles are accepted for specific errors, without equating them to MongoDB semantics.

Diagnostics: exception type and stable code, operation, model and path; a proposed correction where possible. Standard logging and optional metrics, never a mandatory service. Examples of proposed categories: `UnknownFieldError`, `InvalidContractError`, `ConflictingUpdateError`, `RevisionConflictError`, `IndexConflictError`, `UnsupportedTransactionError`. The final names will be fixed when implementing.

## 15. Acceptance criteria

| ID | Case | Verifiable result | Milestone |
| --- | --- | --- | --- |
| A01 | Offline construction | A complete model validates without IO; an invalid input fails | P1 |
| A02 | Metadata and alias | Python name, BSON name and types can be read before connecting; collisions fail | P1 |
| A03 | Two contexts | One class operates on two databases simultaneously without binding or registering it beforehand; the nested scope restores the previous one | P2 |
| A04 | Two assignments | Two sets on different fields are kept; conflict or overlap is rejected | P2 |
| A05 | Disjoint concurrency | Two instances with changes on different paths do not overwrite each other under a partial diff | P3 |
| A06 | Revision | A second write with a stale revision fails in optimistic mode | P3 |
| A07 | Typing | The P0 matrix documents results, and the promised API passes the positive/negative cases | P0 |
| A08 | Codec | Embedded model, ObjectId, dates and alias generate the same BSON on compatible paths | P2 |
| A09 | Dates | Managed fields are correct in the supported compiled operations | P2 |
| A10 | Partial indexes | Two declarations with the same keys and different filters do not disappear: both, or a conflict, are reported | P4 |
| A11 | Contracts | Internal/extra fields are excluded/rejected; changes to the model do not widen an output | P1 |
| A12 | Patch | Omitted and explicit null generate different results; an invalid null fails | P1 |
| A13 | Inspection | Compiling without a DB returns a reproducible command; it does not run | P2 |
| A14 | Transaction | An unsupported transaction fails before an alternative write | P2 |
| A15 | References | Only the id is stored; an ordinary read triggers no related queries | P4 |
| A16 | Filters | Dates, ids and numeric text are converted by metadata, not by global heuristics | P5 |
| A17 | External policy | Filter, sort, projection and includes go through the application's policy | P5 |
| A18 | Count and list | Predicates share compilation, with coherent results on stable data | P4 |
| A19 | No generation | The demonstration works from an installation and Python source code without running a generator | P1 |
| A20 | Origin safety | The core's dependencies do not include FastAPI, a generation CLI or external platforms | P1 |
| A21 | No active context | Running CRUD, explain, cursors or real indexes without a scope or a compatible explicit using fails before reaching the driver; construction and compilation work | P2 |
| A22 | Restoration | On normal exit, exception or cancellation the previous context is restored; if there is none, later execution fails | P2 |
| A23 | Independent tasks | Two concurrent tasks can activate the same OdeemContext or different databases without contamination; tokens are not overwritten | P2 |
| A24 | Inherited validity | A child task with an inherited frame cannot start new operations after the scope closes; an independent task is not invalidated | P2 |
| A25 | Late resolution | The same IR compiles offline and runs in two different contexts; cursors do not migrate between scopes | P2 |
| A26 | Transactional session | Operations inside transaction() use the active session without passing it by hand; incompatible concurrency, a change of context and an invalid scope are rejected | P2 |
| A27 | Activation without schema effects | Activating, exiting or running the first CRUD neither creates nor deletes indexes; inspecting and applying are separate | P4 |
| A28 | Reproducible workspace | The single lockfile allows a locked sync; each member declares its dependencies and the root is not packaged | P0 |
| A29 | Independent installation | A wheel and sdist built without private sources work in a clean environment; the core imports neither extensions nor development tools | Release |
| A30 | Controlled publication | Version/tag/package match; verified artifacts, and publication authorized by hand with a release environment | Release |
| A31 | Static contract | A declared class checkable in Pyright and usable in FastAPI; an incompatible field/type fails when the contract is built | P0 |
| A32 | Creation | Valid input and explicit internal inputs materialize the required id/dates and return a complete entity without false nullability | P0/P2 |
| A33 | using=db | Resolves an explicit target in a managed scope, and evades neither a transaction nor an expired scope | P2 |
| A34 | Concurrency | gather/TaskGroup reject access by child tasks to the owning transactional session | P2 |
| A35 | Streaming | Early closing, abandonment, exception and cancellation neither leak a scope nor resume an invalid cursor | P2/P5 |
| A36 | Atomic modification | find_one_and_update runs one command; return before/after and concurrent conditional claiming are correct | P2 |
| A37 | Go/No-Go | Reproducible comparison, and a spike with an explicit decision before P1 | P0 |

## 16. Implementation plan

| Phase | Deliverable | Exit gate |
| --- | --- | --- |
| P0: Feasibility | Comparative research first; minimal workspace and spikes of fields, contracts and creation | A07, A28, A31, A32 (form of creation), A37; Go/No-Go decision before P1 |
| P1: Metadata and contracts | Offline models, resolver, descriptors, derived models and validation | A01–A02, A11–A12, A19–A20; suite without MongoDB |
| P2: Initial persistence | ContextVar, scopes, codec, IR, compiler, explicit CRUD, find_one_and_update and session | A03–A04, A08–A09, A13–A14, A21–A26, A32–A36 (core); real integration |
| P3: State and concurrency | Partial diff per instance, revision and explicit replace | A05–A06; concurrent and nested cases |
| P4: Schema and queries | Indexes and inspection, references, count and pagination | A10, A15, A18, A27 |
| P5: Integrations | Typed filters, FastAPI adapter, documentation tools | A16–A17; policy and OpenAPI tests |
| P6: Extensions | Migrations, extended aggregations and a possible optional generator | A design doc per extension, with its own requirements and compatibility |

### First publication

The first experimental release is limited to P0–P2: metadata, contracts, context, IR, basic codec, explicit CRUD and atomic modification. Compatible transactions are a guarantee of the executor. P3–P6 are a later roadmap; do not implement diff, save(), the inspector, advanced references, FastAPI, migrations or codegen to reach the release. A minimal workspace now, the publishing pipeline as the release approaches.

Before publishing: confirmed name, LICENSE and NOTICE where applicable, contribution policy, goals and limits, runnable examples, unit CI and CI with a real MongoDB, typing results, declared dependencies, changelog, security instructions and compatibility. Meet A29–A30 and follow the pipeline of sections 4.3–4.4. There is no commitment to a date.

## 17. Alternatives considered

| Alternative | Evaluation | Decision |
| --- | --- | --- |
| Use an existing ODM or extend it | Potentially less maintenance; compare control and semantics | Mandatory research before P1; see RESEARCH.md |
| Fork another ODM | Takes advantage of an implementation; inherits architecture and maintenance obligations | Not an initial strategy |
| Pure PyMongo | Maximum control; leaves repetition and contracts to the consumer | Use it as transport, not as the only API |
| A complete ODM with a web framework | Quick integrations; more surface and coupling | Rejected |
| Mandatory type generation | Precise inference possible; introduces a prior step and artifacts | Rejected |
| A plugin exclusive to one type checker | Can give precision; limits portability between checkers | Not to be used as a requirement |
| Native core from the start | Potential speed; cost of FFI, wheels and maintenance | Deferred until there is evidence |
| Universal database abstraction | Generalizes the interface at the expense of BSON semantics | Outside the initial scope |

## 18. Risks and open decisions

| Risk | Severity | Mitigation / decision |
| --- | --- | --- |
| Typing of dynamic attributes | High | P0 before building the core; explicit, honest fallback |
| Loss of validators when deriving | High | Contract tests; restrictions on dependencies between fields |
| False safety from diff | High | Define units of change, conflicts/revision and supported operations |
| Divergence between BSON and JSON | High | Separate codec, and tests with a real server |
| Changing dependencies | Medium | Public APIs, CI matrix, documented versions and releases |
| Inherited or expired context | High | Scope per activation, restoration, validity check, structured closing and async tests |
| Growth into a platform | Medium | Review each extension's scope in its design doc |
| The optional generator becomes indispensable | Medium | Run the suite and examples without generation in CI |
| Insufficient performance | Unknown | Representative baselines before optimizations |
| Name/license and maintenance | Medium | Validate publication, ownership, notices and people responsible |

### Semantics pending before APIs become stable

- Reading unknown/invalid documents: study compatibility, strict mode and diagnostics. `save()` and `replace()` refuse to delete unknown fields ([design doc](design-docs/saving-and-revision.md)).
- Codec: Decimal128, UUID and its representation, naive datetimes against UTC, precision and unknown types.
- UniqueIndex on text: explicit normalization and collation; EmailStr does not imply case-insensitive uniqueness.
- Read/write concern, read preference and timeout per context/operation.
- Stable pagination: implemented in P4 with a cursor and identity as tie-breaker ([design doc](design-docs/pagination.md)).
- Inheritance of models in one collection: [design doc](design-docs/inheritance.md).
- Discriminated unions of embedded models: [design doc](design-docs/discriminated-unions.md).
- Language policy: everything in the repository is in English. Issues and discussions may also be in Spanish.

Each new feature is designed in [`docs/design-docs/`](design-docs/index.md) and approved before code is written. ADRs are
only for architecture decisions.

The accepted ones are in [`docs/adr/`](adr/index.md). Those for these decisions are still to be written, if confirmed:

- Metadata model and resolution cycle.
- IR, codec and limits of the raw mode.
- uv workspace and distribution limits, which today are partly covered by
  [ADR-0007](adr/0007-license-distribution-and-compatibility.md).

## 19. Public technical references

- [Python 3.14: what's new](https://docs.python.org/3.14/whatsnew/3.14.html)
- [Python 3.14: annotationlib](https://docs.python.org/3.14/library/annotationlib.html)
- [Python 3.14: contextvars](https://docs.python.org/3.14/library/contextvars.html)
- [Python 3.14: asyncio tasks and context](https://docs.python.org/3.14/library/asyncio-task.html)
- [PEP 649: Deferred Evaluation of Annotations](https://peps.python.org/pep-0649/)
- [PEP 749: Implementing PEP 649](https://peps.python.org/pep-0749/)
- [PEP 827: Type Manipulation](https://peps.python.org/pep-0827/) (a proposal, not an operational requirement).
- [Pydantic: documentation](https://docs.pydantic.dev/)
- [PyMongo: documentation](https://pymongo.readthedocs.io/)
- [MongoDB: manual](https://www.mongodb.com/docs/manual/)
- [FastAPI: documentation](https://fastapi.tiangolo.com/)
- [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)
- [uv: Workspaces](https://docs.astral.sh/uv/concepts/projects/workspaces/)
- [uv: Build backend](https://docs.astral.sh/uv/concepts/build-backend/)
- [uv: Building and publishing a package](https://docs.astral.sh/uv/guides/package/)
- [uv: GitHub Actions and Trusted Publishing](https://docs.astral.sh/uv/guides/integration/github/#publishing-to-pypi)
- [PyPI: Trusted Publishing](https://docs.pypi.org/trusted-publishers/)

These references serve as points of technical validation; they do not claim that Odeem's API examples are implemented, nor that every planned capability is verified for specific versions.

## 20. Resolution

The first implementation must not start by building a platform or a native layer. It must show that a Python model that can be validated, its public metadata and its derived contracts can produce precise and safe MongoDB operations in a scope that is explicitly activated, and resolved and verified by Odeem when executing.

The proposal will be validated by the spike and the acceptance criteria, not by promises of performance or inference. If an abstraction does not demonstrably improve the developer experience, it will be simplified or removed.
