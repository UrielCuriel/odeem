---
title: "Odeem: Research & P0 Feasibility Plan"
version: 0.1.0-draft
design_baseline: 0.4.0-draft
date: 2026-12-24
status: Planned
---

# Research and feasibility of Odeem

This is the research plan, not a report of results. The comparison has not been run and the proposed APIs have not been validated. The [reference](REFERENCE.md) and the [design](DESIGN.md) set the baseline. Its purpose is to decide whether building an independent ODM makes sense before starting P1.

## 1. Research question

Does the combination of public offline metadata, reusable contracts, inspectable expressions and a bounded execution context bring a verifiable improvement over an existing ODM or a small extension on top of PyMongo?

Do not set out to show that Odeem wins. If another solution satisfies the cases with less complexity and maintenance, evaluate adopting or extending it. The result may be to abandon, reformulate or continue.

## 2. Order and deliverables

1. **R0, functional benchmark of alternatives:** inventory of APIs, licenses, compatibility and tests.
2. **R1, typing spike:** field selector, operators and offline Pydantic models.
3. **R2, contracts and creation spike:** declared class and dynamic form, validation, FastAPI and life cycle.
4. **R3, context spike:** scope, explicit using, sessions, tasks and streaming.
5. **R4, decision:** ADRs, design docs and a Go/No-Go record; only then P1.

The tests can live in an isolated research area. Do not create empty packages, a production core or release workflows, or publish distributions, during this stage. Keep a reproducible environment with uv when the experiments are run.

## 3. Alternatives to evaluate

| Candidate | Reason for including it | Status |
| --- | --- | --- |
| Beanie 2.x | Reference ODM with Pydantic, permissive license in the historical branch | Version and license still to be verified |
| Beanie 3.x | Metadata/platform direction; compare public capabilities and terms of use | Pending; do not port code or assume equivalence with 2.x |
| ODMantic | Approach based on models and a MongoDB engine | Pending |
| MongoEngine | Established ODM, a contrast in ergonomics and query model | Pending; mark sync/async differences |
| LightODM | Minimal alternative; check the real cost of extending it | Pending |
| PyMongo + Pydantic | Baseline of the driver and a small layer of one's own | Pending |

Consult official documentation, the versioned distribution, the license and the authorized repository. If a library does not work on Python 3.14, record installation and compatibility separately; try, when possible, its supported version in an isolated environment without confusing it with the evaluation on 3.14. The license terms and public API of each version will be verified before running or distributing tests; do not copy restricted code.

## 4. Common fixture

Use synthetic entities, without real data: Note (id, title, body, internal_tag, created_at, updated_at), Tag (id, label) and a reference. Include a BSON alias, a string constraint, an embedded document and a custom identifier. For indexes use two synthetic partial filters and a case of text uniqueness whose collation is explicit.

A real temporary MongoDB with two independent databases; for transactions use a compatible topology and an incompatible one for testing. Record exact versions of Python, uv, Pydantic, driver, ODM, MongoDB, OS, validation settings and type checkers. Do not present latency differences as a benchmark if the conditions are not controlled.

## 5. R0 matrix: functional comparison

The cases are conceptually the same; do not require Odeem's syntax to pass. Each result is classified as native, documented extension, workaround, not available or not verified. State the effort and the restrictions of the extension instead of reducing it to yes/no.

| Case | Test | Expected evidence |
| --- | --- | --- |
| R01 | Complete valid/invalid model without MongoDB | Reproducible result and error |
| R02 | Public offline metadata: type, alias, index, internal field | Public API and output |
| R03 | Creation/patch/output contracts with shared constraints | Types, validators, exposure and OpenAPI |
| R04 | Same model in two databases at once | Isolation, and no mutation of the class |
| R05 | Typed selector, existing/nonexistent, and incompatible value | Diagnostics of Pyright, ty, mypy |
| R06 | Inspecting a filter/update without running it | Reproducible command and alias |
| R07 | Two chained sets, and a parent/child conflict | Final BSON, error or limitation |
| R08 | Disjoint changes by two readers; replace with unknown fields | Final state and policy |
| R09 | Partial indexes with the same keys, different options | Real catalog, conflict if any |
| R10 | Date managed by insert/update, and encoding of an embedded model | BSON value, behavior of raw |
| R11 | Reference by id without implicit loading | BSON and number of queries |
| R12 | Filter/sort/projection/count and alias | Coherent results on stable data |
| R13 | find_one_and_update, return before/after, concurrent claiming | Result and a single command |
| R14 | Real transaction, error if not supported | Session, rollback and diagnostic |
| R15 | Compatibility, license and extension through public API | Primary source, version and estimated cost |

For each alternative and case, keep a link to public evidence and, when the license allows it, the original test script, commands, observed results and limitations. Explicitly record the cases not tested. An isolated failure does not prove that a library is unsuitable: evaluate a thin extension and document the cost of maintaining it.

## 6. R1: static prototype

Primary: Pyright with strict configuration and positive/negative fixtures. Secondary: ty and mypy; record differences and versions, without turning the three into identical promises.

Compare a dual-access descriptor, a namespace of fields, a function fields(Model), explicitly declared fields and alternatives with optional stubs. Integrate them with Pydantic using public APIs. Avoid a second manual definition of each field; measure what is repeated.

| Case | Required result |
| --- | --- |
| S01 | A Note instance returns the attribute's normal type |
| S02 | The recognized selector allows comparing and setting a correct value |
| S03 | A nonexistent field produces a static error |
| S04 | An incompatible value produces a static error through an explicit method |
| S05 | A field of another model is rejected statically if the selector allows it, and always at runtime |
| S06 | Pydantic validation still works without a DB, without an exclusive plugin or mandatory codegen |
| S07 | Nested models, lists, references, inferred results and aliases: document what is viable and what the fallback is |

Cases S01 to S06 must pass for the basic API that claims to be type-safe. S07 bounds the scope; do not promise universal inference. Use static compilation tests that tell expected errors from unrelated failures.

## 7. R2: contracts and life cycle

Compare a declared class Contract[Note], a conventional Pydantic class with a reusable type alias, and a dynamic runtime contract. Test an endpoint with a declared parameter, OpenAPI, field constraints, aliases, validators that depend on missing fields, internal fields, extras, a patch with omitted vs null, and the typing of the response. Building a class through a runtime call does not count as inference.

Test creation without id/dates in the input contract; a complete entity with required id/dates. Separate values generated in the client, values managed on insert, and explicit business data. Validate that a conceptual insert returns a complete entity, without an incompatible sentinel or false nullability. Record the step that P2 requires to check a real driver operation.

## 8. R3: context and concurrency

- Activate, nest, exit, exception and cancellation; confirm restoration.
- Same database and different databases in independent tasks; no mutable token shared by context.
- A child task created inside the scope, which operates inside it or after it closes; do not accept an expired scope.
- gather/TaskGroup inside a transaction: reject access by child tasks to the owning session, and a change of context.
- Activation per FastAPI request compared with lifespan and streaming; test early closing of the generator and cancellation.
- Explicit using=db without a scope: resolve in a managed scope; conflict with an active session, expiry and a cursor that cannot migrate.
- Test the read/execution contract without building a complete ODM yet. The guarantees of the frame do not replace the driver's semantics or resources.

## 9. R4 / P0 decision gate

| Gate | Go if… | No-Go if… |
| --- | --- | --- |
| Alternatives | At least one set of valuable cases is identified that an existing solution does not reasonably cover with public API or a small extension | A library or a minor extension satisfies the cases and costs less to maintain |
| Typing | S01 to S06 pass in Pyright; no mandatory codegen, exclusive plugin or private/unstable APIs | There is no verifiable selector, it destroys Pydantic's ergonomics, or it requires repeating every field by hand |
| Contracts | A declared class that can be typed and used in Pydantic/FastAPI, shared constraints, positive selection and a form of creation that can be validated | Semantics cannot be reused without losing safety or depending on incompatible magic |
| Context | The scope/using prototype confirms isolation, restoration and rejection of validity/session cases; pending risks are bounded | Unresolved leaks, a shared session or an ambiguous target without viable controls |

Record Go, Rethink or No-Go with tests, alternatives and a reasoned decision. Rethinking requires changing the proposal and repeating the critical cases. Do not build P1 just because a document of results exists. If it is Go, the first release stays limited to P1 and P2.

## 10. Record format per experiment

```text
ID / date:
Candidate and version:
Hypothesis:
Environment and commands:
Script/path/reference:
Expected result:
Observed result:
Status (pass/fail/partial/not-run):
Limitation, alternative or cost of extension:
Decision:
```

The research must produce a comparison table with verifiable evidence, a typing matrix, results for contracts and context, ADRs for the selector and the context, a design for contracts and creation, and an explicit decision. It is not assumed that the project will continue, or that the illustrative APIs can be implemented.
