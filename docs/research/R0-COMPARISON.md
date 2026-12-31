---
title: "Odeem: R0, comparison with existing ODMs"
date: 2026-12-24
design_baseline: 0.4.0-draft
status: Completed, pending review
---

# R0: comparing Odeem with existing ODMs

## 1. Conclusion

**Alternatives gate: Go.** I recommended continuing with P1 and P2, without widening that scope, and Uriel approved it on 2026-12-24.

- No library tested offers, at the same time, contracts derived from the model, a field selector with checkable types, and a context that is resolved when executing and fails if there is none. That set is Odeem's gap.
- The [P0 prototype](https://github.com/UrielCuriel/odeem/pull/1) covers that gap. I put it through the same harness as the others: it is the only one that detected every type error in Pyright, mypy and ty.
- Much of the rest already exists. Beanie 3 brings models without a connection, blocks per database, diff and optimistic revision. Mongoz brings an index plan, immutable queries and validated patches.
- A layer of one's own, 64 lines over PyMongo and Pydantic, solves context, aliases, dynamic contracts, atomic modification and an ambient session. It does not give static typing, validation of values in filters, conflict detection or scope validity.

Odeem's value is in those four things. The prototype takes about 1750 lines to give them, and declares fields as `title: Attr[str]` instead of `title: str`. Uriel accepted that way of declaring fields on 2026-12-24. If the rest of the cost turns out not to be worth it, the reasonable alternative is the small layer, not another ODM.

**About Beanie:** the 2.x branch is still Apache-2.0, but declares Python `<3.14`. 3.x changed to Business Source License 1.1 and [does not accept external pull requests](https://github.com/BeaniePlatform/beanie/blob/main/CONTRIBUTING.md). Contributing the improvements to Beanie 3 is no longer a way.

## 2. What was compared and how

The criteria come from the problems described in [REFERENCE.md §2](../REFERENCE.md) and from cases R01 to R15 of [RESEARCH.md §5](../RESEARCH.md). Each case was run against a real MongoDB 9.0.9, as a replica set and standalone, recording the commands the driver sends. The code and the unedited output are in [research/r0](../../research/r0/README.md).

| Candidate | Version | Published | License | Declared Python | Driver | API |
| --- | --- | --- | --- | --- | --- | --- |
| Beanie 2 | [2.2.1](https://pypi.org/project/beanie/2.2.1/) | 2026-12-23 | Apache-2.0 | `>=3.10,<3.14` | PyMongo Async | async |
| Beanie 3 | [3.0.0b2](https://github.com/BeaniePlatform/beanie) | 2026-12-24 | **BUSL-1.1** | `>=3.11,<3.16` | PyMongo Async and sync | async and sync |
| ODMantic | [1.1.0](https://pypi.org/project/odmantic/) | 2026-01-24 | ISC | `>=3.8` | Motor | async and sync |
| MongoEngine | [0.29.3](https://pypi.org/project/mongoengine/) | 2026-03-10 | MIT | `>=3.7` | PyMongo | sync |
| LightODM | [0.2.0](https://pypi.org/project/lightodm/) | 2026-02 | Apache-2.0 | 3.8 to 3.12 in classifiers | Motor and PyMongo | async and sync |
| Mongoz | [0.15.0](https://pypi.org/project/mongoz/) | 2026-09-04 | 3-clause BSD | `>=3.10` | PyMongo Async | async |
| PyMongo + Pydantic | [4.20.3](https://pypi.org/project/pymongo/) and 2.14.4 | 2026-12-10 | Apache-2.0 and MIT | `>=3.11` and `>=3.10` | its own | async and sync |

The **Odeem P0** column is the prototype at commit `06b987f` of [PR 1](https://github.com/UrielCuriel/odeem/pull/1), not a published version.

Mongoz was not in the plan. I added it because it is active, uses PyMongo Async and Pydantic, and its design is among the closest to Odeem.

Left out, without testing: uMongo 4.0.0 (based on marshmallow), Django MongoDB Backend (requires Django), Bunnet and PyMODM (no versions since 2024 and 2020) and Redis OM (another database).

**Compatibility notes**

- Beanie 2.2.1 gave the same results on 3.14.6 as on 3.13.18 in these cases, but its metadata excludes 3.14, so it has no declared support. `uv` installs it on 3.14 without complaint, because it does not apply the upper bound.
- ODMantic and LightODM depend on Motor, [marked as deprecated since 14 May 2026](https://www.mongodb.com/docs/languages/python/pymongo-driver/reference/migration/). In ODMantic the migration is requested in [issue 516](https://github.com/art049/odmantic/issues/516), which is still open.
- MongoEngine has no async API. It is requested in [issue 2902](https://github.com/MongoEngine/mongoengine/issues/2902).

## 3. Results matrix

**N** native · **E** small extension with public API · **W** workaround · **✗** not available · **?** not verified · **⚠** fails silently or with an unexpected effect (detail in §4)

| Case | Beanie 2 | Beanie 3 | ODMantic | MongoEngine | LightODM | Mongoz | PyMongo + layer | Odeem P0 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| R01 Model without a connection | ✗ | N, except with `Link` | N | N, validates when `validate()` is called | N | N, with a `Registry` | N | N |
| R02 Metadata without a connection | W | W | N partial | W, `_` attributes | W | N partial | E | N |
| R03 Derived contracts | ✗ ⚠ | ✗ ⚠ | ✗ | ✗ | ✗ ⚠ | ? | E, no static type | N |
| R04 Two databases at once | W | N ⚠ | N, one engine per database | N ⚠ | E | N, explicit `using()` | E | N |
| R05 Typed selector | partial | partial | partial | ✗ | ✗ | ✗ | ✗ | N |
| R06 Inspecting without running | N, requires init | N, requires init | N, filters only | W, requires a connection | ✗ | W | E | N |
| R07 Two `set`s and conflicts | **⚠ loses data** | N | N when saving | N | ? | N | ? | N, rejects the conflict |
| R08 Concurrent writes | N if enabled ⚠ | N if enabled ⚠ | N ⚠ | N ⚠ | ✗ ⚠ | N with `update()` | E | ? |
| R09 Partial indexes | **⚠ loses indexes** | **⚠ loses one, warns** | N | N | ✗ | N, with a plan | N | ✗ yet |
| R10 Managed dates | W ⚠ | W ⚠ | ✗ | ✗ | ✗ | N ⚠ | ✗ | N |
| R11 Reference without loading | N, stores `DBRef` | N, stores `DBRef` | ✗, always `$lookup` | N with `LazyReferenceField` | ✗ | ? | ? | ✗ yet |
| R12 Filter, sort and count | N ⚠ | N ⚠ | N, no projection | N | W | N | E | N |
| R13 `find_one_and_update` | N | N | W | N | W | W | E | N |
| R14 Transactions | N ⚠ | N ⚠ | N ⚠ | ✗ ⚠ | ✗ | N ⚠ | E | N |

R05 is detailed in §5, and R15 (license and compatibility) in §2 and §6.

## 4. Findings by aspect

### 4.1 Models and metadata without a connection (R01, R02)

In Beanie 2, `Note(title="Hola")` before `init_beanie()` raises `CollectionWasNotInitialized`. A test that only validates data needs a database or a substitute. Beanie 3 fixes it for models without `Link`; with `Link` it still requires initialization.

In both versions, `Note.title` as an expression does not exist until initialization (`AttributeError`). Neither do the collection name and settings. Before connecting, only Pydantic's `model_fields` is left.

ODMantic documents `+Note` and `+Note.field` to get the collection and the BSON key without a connection. No library exposes fields, aliases, indexes and rules in a single public descriptor.

### 4.2 Contracts (R03)

None of the libraries run derives creation, patch or output models. I did not run this case in Mongoz, and its documentation does not mention it. When the document itself was used as the body of a FastAPI endpoint, Beanie 2, Beanie 3 and ODMantic accepted an `id` chosen by the client, an injected `internal_tag` and a false `created_at`, and answered 200. The unknown field was ignored instead of rejected.

⚠ `Field(exclude=True)` does not work for internal fields. In Beanie 2, Beanie 3 and LightODM the field **is not stored in MongoDB**, without a warning: a `password_hash` marked that way is lost. Beanie 3 documents it as the way to exclude a field from storage. ODMantic rejects the parameter.

The layer of one's own with `create_model` inherited constraints, rejected extras, told omitted from null and produced correct OpenAPI. The result is dynamic, so the type checker does not know its fields. Odeem's prototype does the same with a declared class and, moreover, prevents declaring an internal field by mistake.

### 4.3 Context and several databases (R04)

- **Beanie 2:** the class is bound to the last database initialized. A second `init_beanie()` changed the target of the whole process.
- **Beanie 3:** `async with Database(...)` isolates concurrent tasks. Four behaviors separate it from Odeem's design:
  - Outside a block it writes to the default database, without an error. [Its documentation warns about it](https://github.com/BeaniePlatform/beanie/blob/main/docs/odm/multiple-databases.md).
  - The query is bound to the database where it is built, not to that of the scope where it runs.
  - A database not prepared with `add_database()` gives `DatabaseMismatchError`.
  - A child task can keep writing after the block closes.
- **ODMantic:** one engine per database. It is simple and safe, in exchange for passing the engine everywhere.
- **MongoEngine:** ⚠ `switch_db` modifies the class. With two threads, the documents ended up mixed in both databases. Also, `Plain.objects.using("b").create(...)` stored in the default database.
- **Mongoz:** `using("database")` worked under concurrency, but it has to be passed on in each query.
- **Odeem P0:** without a block it gives `NoActiveContextError`; the query uses the database of the scope where it runs; the late child task receives `ExpiredContextError`.

### 4.4 Queries (R06, R12)

- Among the alternatives, only MongoEngine checks a filter's value: it tries to convert it, and fails if it cannot. Odeem P0 also validates it. `Note.meta.rating > "not an int"` arrives as is in Beanie and ODMantic.
- A misspelled nested field: Beanie 2 generates `{"meta.ratign": 1}`; Beanie 3, ODMantic and MongoEngine reject it. Mongoz even accepts a nonexistent top-level one.
- ⚠ In Beanie 2 and 3, `sort("-internal_tag")` sends the Python name and not the alias `itag`. MongoDB does not find the key and returns another order, without an error.
- In Beanie 2 and 3, `count()` respects the query's `limit`: it returned 2 where there were 3. It matters for pagination. Odeem P0 did the same at the commit measured (`06b987f`); commit `8ac3d60` of PR 1 changed it to return the filter's total.

### 4.5 Writes (R07, R08, R13)

⚠ **Beanie 2.2.1 loses changes when `Set`s are chained.** The operators are combined with `dict.update()`, so the last `$set` replaces the previous one:

```python
await Plain.find_one(...).update(Set({Plain.title: "t1"}), Set({Plain.body: "b1"}))
# command sent: {"$set": {"body": "b1"}}, without title and without an error
```

Beanie 3 merges them. The parent/child conflict (`meta` and `meta.rating`) is rejected by the server in Beanie 2, Beanie 3 and MongoEngine; none of the three detects it before sending. Odeem P0 does reject overlaps when compiling.

Two readers change different fields and save:

| | `save()` by default | Alternative | Saving a document already deleted |
| --- | --- | --- | --- |
| Beanie 2 | The second overwrites the first | `use_state_management`, `use_revision` | Inserts it again |
| Beanie 3 | The second overwrites the first and deletes undeclared keys | The same | Inserts it again |
| ODMantic | Keeps both; an embedded model is replaced whole | No revision | ⚠ Creates an **incomplete** document |
| MongoEngine | Keeps both, also in embedded models | Manual `save_condition` | ⚠ Creates an **incomplete** document |
| LightODM | The second overwrites the first | None | Inserts it again |
| Mongoz | The second overwrites the first | `update()` with explicit fields | `DocumentNotFound` error |

The incomplete document appears because they send only the changed fields with `upsert=True`.

In R13, 25 concurrent claims on 10 documents gave 10 distinct winners in Beanie, MongoEngine, ODMantic (with the raw collection) and the layer of one's own.

### 4.6 Indexes (R09)

⚠ Beanie 2.2.1 identifies an index by its sorted field names, without direction or order. Observed consequences:

- Two partial unique indexes on `code` with different filters: only the last is created. The uniqueness rule of the first does not exist on the server.
- `(a, b)`, `(b, a)` and `(a, -b)`: only the last of the three is created.

Beanie 3 solves the second case. In the first it still discards one, although it now says so in the log.

ODMantic, MongoEngine and Mongoz create both indexes. MongoEngine creates indexes on the model's first use, which Odeem wants to avoid (A27). Mongoz is the best reference: `plan_indexes()` returns a read-only plan with the actions `create`, `recreate`, `retain_unmanaged` and `name_conflict`.

### 4.7 Dates and encoding (R10)

None keeps `updated_at` on every path. With hooks, Beanie 2 updates it in `save()` and `document.set()`, but not in updates by query. Beanie 3 no longer does it in `document.set()`. In Mongoz, `auto_now=True` did not change the value in `save()`, `update()` or an update by query.

ODMantic only accepts naive or UTC dates: it rejected one with a `-06:00` offset. MongoEngine and Mongoz returned it naive, already converted to UTC.

A Pydantic embedded model passed to the raw collection fails with `InvalidDocument` in Beanie, ODMantic and LightODM. Beanie's operators do encode it.

### 4.8 References (R11)

- **Beanie** stores `DBRef` and loads nothing by itself. With `fetch_links=True` it makes a single `aggregate`, and the field changes type between `Link` and the document.
- **ODMantic** stores only the id, but each read adds `$lookup`. An orphan reference makes the whole read fail.
- **MongoEngine** loads on access: reading 3 documents and their reference cost 1 + 3 queries. `LazyReferenceField` avoids it.

`Ref[T]`, with only the id and explicit loading, matches none of those tested.

### 4.9 Transactions (R14)

Rollback works where there is support, and none of those tested on standalone (Beanie 2 and 3, ODMantic and the layer) writes outside the transaction as a substitute: all of them propagate the error.

⚠ The problem is passing the session by hand. In Beanie, ODMantic and Mongoz, forgetting `session=` or using the wrong engine inside the block writes outside the transaction, and that document survived the rollback. MongoEngine 0.29.3 has no transaction API, and `save(session=...)` accepts the argument without using it.

The layer of one's own, with the session in the `ContextVar`, left no documents after the rollback.

## 5. Static typing (R05)

Pyright 1.1.414 in `standard` mode, mypy 2.5.0 `--strict` and ty 1.5.0. Table for Pyright, the project's primary type checker:

| Case | Beanie 2 | Beanie 3 | Beanie 3 with `ref()` | ODMantic | Mongoz | LightODM | Odeem P0 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Accepts a correct filter | yes | **no** | yes | yes | yes | yes | yes |
| Detects a nonexistent field | yes | yes | yes | **no** | **no** | **no** | yes |
| Detects `>` with a wrong type | yes | yes | **no** | yes | **no** | **no** | yes |
| Detects `==` with a wrong type | **no** | yes, by accident | **no** | **no** | **no** | **no** | yes |
| Detects a field of another model | **no** | yes, by accident | **no** | **no** | **no** | **no** | yes |
| Detects a wrong value in `Set` | **no** | **no** | ? | no API | **no** | **no** | yes |
| Accepts sorting by a field | **no** | **no** | yes | yes, with `query.desc()` | yes, with text | yes, with text | yes |
| Infers the result of `find_one` | yes | **no** | ? | yes | yes | yes | yes |

- "By accident" means that Beanie 3 rejects every `==` expression, correct or not: the type checker sees a `bool`, and `find()` no longer accepts it.
- Beanie 3 offers a mypy plugin that I did not test. Pyright does not support plugins.
- In ODMantic, `Note(title="a")` without `id` gives an error in all three type checkers, although it is valid at runtime.
- MongoEngine does not distribute types, and Pyright does not recognize `objects`. A PyMongo `Collection[TypedDict]` types documents and results, not filters or updates.
- Pyright's `strict` mode marks more lines, many because of unknown types in the library and not because of the error being looked for. Everything is in `results/typing_*.json`.

**Implication:** the form `Note.title == "a"` does not meet S04 and S05 in Pyright, and a function like `ref()` is not enough if the operator accepts `Any`. The prototype's `FieldRef[M, T]`, with `eq(value: T)`, does meet them. It was right in the fixture's 13 cases in Pyright (`standard` and `strict`), mypy and ty.

## 6. Other aspects

### Features available

According to each project's documentation; they were not tested. "—" means that I did not find it documented.

| | Beanie 2 | Beanie 3 | ODMantic | MongoEngine | LightODM | Mongoz | Odeem (proposed) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Inheritance | yes | yes | [no](https://github.com/art049/odmantic/issues/395) | yes | — | yes | after R0: [design doc](../design-docs/inheritance.md) |
| Migrations | yes | yes | — | manual guide | — | — | P6 |
| Hooks or signals | yes | yes | [no](https://github.com/art049/odmantic/issues/175) | yes | — | yes | to be defined |
| Soft delete | yes | yes | — | — | — | — | not planned |
| Query cache | yes | yes | — | — | — | — | not planned |
| Views and time series | yes | yes | — | — | — | — | not planned |
| Field encryption | — | yes | — | — | — | — | not planned |
| Panel, MCP, auth and queue | — | yes | — | — | — | — | out of scope |

Whoever comes from Beanie will miss inheritance, migrations and hooks above all.

### License and governance

- [Beanie 3 uses BSL 1.1](https://github.com/BeaniePlatform/beanie/blob/main/LICENSE). Free in production only below 10 million dollars of annual revenue and 250 people. Each version becomes GPL-2.0 or later on its change date (2029-12-22 for this one). Its code cannot be reused in an Apache-2.0 project.
- Beanie 2 keeps Apache-2.0. I found no public commitment on how long it will receive fixes.
- ODMantic has the issue ["Is the Project Dead?"](https://github.com/art049/odmantic/issues/513) open. It published 1.1.0 in January 2026.
- LightODM has one star on GitHub and its last commits are from February 2026: it is more an example of minimal size than a dependency.

### Indicative performance

Reading 5000 small documents with one embedded model, local server, Python 3.14.6, 7 repetitions:

| | Median (ms) | Range (ms) |
| --- | --- | --- |
| PyMongo, dictionaries | 8 | 7 to 8 |
| PyMongo + `model_validate` | 24 | 18 to 48 |
| ODMantic | 37 | 35 to 60 |
| Beanie 2.2.1 (3 rounds) | 58 to 77 | 57 to 89 |
| Beanie 3.0.0b2 (3 rounds) | 94 to 132 | 89 to 161 |
| MongoEngine | 139 | 133 to 153 |

It is not a benchmark: a single machine, a single type of operation and high variation between rounds. It serves for one idea: validating with Pydantic costs more than the driver, and Odeem's layer should be measured against the second row. I did not measure Mongoz or LightODM.

The measurement of Odeem against PyMongo, Pydantic and Beanie 2.4.0 is in [P3-PERFORMANCE.md](P3-PERFORMANCE.md).

## 7. Beanie's problems and Odeem's answer

| Problem from [REFERENCE.md §2](../REFERENCE.md) | Beanie 2.2.1 | Beanie 3.0.0b2 | Odeem proposes | Real difference |
| --- | --- | --- | --- | --- |
| Metadata only after connecting | Confirmed | Remains for expressions, settings and `Link` | Offline descriptor (A02) | Yes |
| Model unusable without a database | Confirmed | Solved without `Link` | A01 | Only against 2.x |
| Nonexistent fields or wrong types without a warning | Confirmed in nested ones and values | Fields solved, values not | Validation in the IR and a typed selector | Yes, checked in P0 |
| Updates silently discarded | Confirmed | Solved | Merge or rejection (A04) | Only against 2.x |
| Accidental full replacements | Confirmed | Broader: deletes undeclared keys | Explicit `replace()` and diff | Yes |
| Global state per model | Confirmed | Partial: silent default database | Mandatory scope when executing (A21, A25) | Yes |
| Declared indexes that do not exist | Confirmed | Partial | Read-only plan (A10, A27) | Yes against Beanie, not against Mongoz |
| Contracts repeated by hand | Confirmed | No change | `Contract[T]` (A11, A31) | Yes, against all those run |

## 8. Recommendations for the design

1. **Declare fields with `Attr[T]`.** Decided by Uriel on 2026-12-24. The typed selector is what separates Odeem from a small layer, and that is its visible price.
2. **Diff without `upsert`.** Saving a deleted document must fail, as in Mongoz. Add it to the P3 criteria.
3. **`Internal` independent of `Field(exclude=True)`**, with a test that the field is stored.
4. **Do not accept field names as text** in sorting or projection. The prototype already avoids it by requiring a field reference.
5. **Keep `count()` ignoring `skip` and `limit`**, because of A18. The prototype has done so since commit `8ac3d60`, later than these measurements.
6. **Take the vocabulary of Mongoz's `plan_indexes()` as a reference** for the inspector of §12.
7. **Keep `updated_at` inside the compiled command**, as the prototype already does. Hooks do not cover updates by query.
8. **Add Mongoz to RESEARCH.md §3**, and update Beanie 3's license there, which is now verified.

## 9. Limits of this comparison

- Beanie 3 is a beta published on the same day as the tests. R0 should be repeated with the stable version.
- I tested one version of MongoDB (9.0.9), without sharding. The MongoDB minimums are still not fixed.
- Streaming, cancellation, bulk writes, aggregations, inheritance and migrations were not tested.
- The cases marked **?** were not run. The classification N, E and W is my judgment on the recorded facts.
- The cases come from Odeem's requirements, so they favor it: they measure what Odeem wants to solve, not the maturity or breadth of each library. The prototype has no delete, `save()`, real indexes or references.
- The layer of one's own is a demonstration, without tests or handling of edge cases. Its real size in production would be larger.
