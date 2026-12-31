---
title: "Odeem: Results of the P0 spike (R1, R2 and R3)"
date: 2026-12-24
status: Proposed
design_baseline: 0.4.0-draft
---

# Results of the P0 spike

The typing, contract and context gates of [RESEARCH.md](../RESEARCH.md) §9 pass with the prototype in `packages/odeem`.
Uriel decided **Go** ([ADR-0009](../adr/0009-go-after-p0.md)). This document describes P0; what changed afterwards is at the
end.

| Gate | Result | Condition or limit |
| --- | --- | --- |
| Typing (R1) | Passes S01–S07 in strict Pyright | Fields are declared `title: Attr[str]`, not `title: str` |
| Contracts (R2) | Passes | A `@field_validator` of the model is not inherited: it is rejected with an error |
| Context (R3) | Passes | A generator that activates a context leaves it visible to its caller while it is suspended |
| Alternatives (R0) | Evaluated separately, in [R0-COMPARISON.md](R0-COMPARISON.md) | Go in R4 |

## Environment

Python 3.14.6, Pydantic 2.14.4, PyMongo 4.20.3, FastAPI 0.168.4, MongoDB 8.3.18 (a single-node replica set and a
standalone server), Pyright 1.1.414 in strict mode, mypy 2.5.0 `--strict`, ty 1.5.0, uv 0.11.32, Ubuntu 24.04. The exact
versions of the dependencies are in `uv.lock`. No other versions of MongoDB, Pydantic or PyMongo were tested, nor a sharded
cluster.

```bash
docker run -d --name odeem-rs -p 127.0.0.1:27117:27017 mongo:8 --replSet rs0 --bind_ip_all
docker exec odeem-rs mongosh --quiet --eval \
  'rs.initiate({_id:"rs0",members:[{_id:0,host:"localhost:27017"}]})'
docker run -d --name odeem-sa -p 127.0.0.1:27118:27017 mongo:8
export ODEEM_MONGO_RS='mongodb://127.0.0.1:27117/?directConnection=true'
export ODEEM_MONGO_STANDALONE='mongodb://127.0.0.1:27118'

uv sync --all-packages --locked
uv run pytest                                     # without the variables it skips the MongoDB tests
uv run python research/p0/typing/run.py --strict  # typing matrix
uv run python research/p0/demo.py                 # complete walkthrough
```

## R1: Field selector

Three candidates were compared. Each case is a line that must pass or fail; an error on another line counts as a failure,
so that a negative case is not approved because of an unrelated error.

| Case | A: `Attr[T]` | B: `fields(Note)` + `col()` | C: `Note.title == x` (control) |
| --- | --- | --- | --- |
| S01 value on the instance | Passes in all three | Passes in all three | Not tested |
| S02 correct selector and value | Passes in all three | Passes in all three | Passes in all three |
| S03 nonexistent field | Passes in all three | Passes in all three | Passes in all three |
| S04 incompatible value | Passes in all three | Passes in all three | Fails in ty; in Pyright and mypy it depends on strict mode |
| S05 field of another model | Passes in all three | Fails in all three | Fails in all three |
| S06 constructor | Passes in all three | Not tested | Not tested |
| S07 nested, lists and nullable | Passes in all three | Fails when traversing an optional embedded document | Not tested |

"All three" are Pyright, mypy and ty. The forms with a plugin, stubs or a hand-written namespace were not prototyped: the
P0 criteria exclude them as a requirement.

A is chosen ([ADR-0002](../adr/0002-field-selector.md), accepted). B keeps Pydantic's normal annotations, which is its real
advantage, but does not tell which model a field belongs to.

In A, ty does not detect inserting a contract of another model (`Note.insert(OtherCreate(...))`). Pyright and mypy do, and
at runtime it is always rejected.

## R2: Contracts and creation

| Check | Result |
| --- | --- |
| The declared class repeats name and type, and inherits constraints and validators from `Annotated` | Passes |
| Nonexistent field, different type or nullability, or internal field | Error when defining the class |
| Embedded document with internal fields | Error; requires a nested `Contract` |
| Patch: omitted against `null` | Passes with `title: str = omitted()`, without making the field nullable |
| Dynamic contract `Note.contract(...)` | Validates at runtime; no static inference of fields |
| FastAPI: input, `response_model`, 422 and OpenAPI | Passes; internal fields do not appear in the schema |
| Creation without id or dates, which returns the complete entity | Passes, offline and against MongoDB |

Limits:

- Model validators (`@model_validator`) run on insert, with the complete entity, but **not in a partial update**. Whether
  `update()` should warn about it or reject it is still to be decided.
- Reading an omitted field raises `AttributeError`, although the type checker sees it as `str`.
- Two contracts with the same name and different shapes do not produce an error yet (DESIGN.md §6.1).
- `metadata()` reads `__pydantic_decorators__`. Pydantic documents it on `BaseModel`, but its type is in an internal
  module, so it is the most fragile point with regard to new versions.

## R3: Context and concurrency

| Check, against a real MongoDB | Result |
| --- | --- |
| Without a context, every operation fails before reaching the driver | Passes |
| A query built in one scope uses the scope in which it runs | Passes |
| Restoration after normal exit, exception and cancellation | Passes |
| Twenty tasks with the same `OdeemContext`, two databases and nesting | Passes |
| A child task operates inside the block and receives `ExpiredContextError` afterwards | Passes |
| Leaving the block waits for operations in progress | Passes |
| `using=` makes up for the lack of a scope, but neither contradicts it nor revives an expired one | Passes |
| Transaction: commit, rollback on error and on cancellation | Passes |
| `gather` or `TaskGroup` inside a transaction | Rejected |
| Server without transactions | Error before writing |
| Cursor: early closing, closing with the scope, and no migration to another | Passes |
| FastAPI: activation per request and `StreamingResponse` | Passes |

Two findings that change the design ([ADR-0005](../adr/0005-execution-context.md)):

1. `async with db:` cannot close properly from another task, because `db` is shared and does not know which activation is
   ending. It happens with abandoned generators. It is detected with an error, and `async with db.scope():` is added:
   single-use, and it does close from any task.
2. Python does not isolate a `ContextVar` inside an asynchronous generator. If a generator activates a context, whoever
   consumes it also sees it between one `yield` and the next. FastAPI depends on that same behavior for its dependencies
   with `yield`, so it cannot be forbidden. Odeem's cursors (`query.stream()`) activate nothing and do not have the problem.

## What the prototype brings forward from P2

R3 needed real operations, so there is a minimal version of codec, queries, insert, update and `find_one_and_update`. It
covers A03, A04, A08, A09, A13, A14, A21–A26 and A32–A36 in the cases tested, but it is prototype code.

It does not include: delete, `save()`, diff, optimistic revision, real indexes, `Ref[T]`, aggregations, upsert or
`replace()`. `UniqueIndex` is read as metadata and creates nothing. A document's unknown keys are ignored when reading and
kept when updating.

A28 is met. The wheel was also installed and imported in a clean environment, without FastAPI; the sdist was built, but was
not tested installed (A29).

## Resolved in P1 and P2

- `update()` rejects a model with `@model_validator`, unless `without_model_validators()` is requested.
- Two dynamic contracts of the same model with the same name and different shapes give an error. It is not checked in
  declared classes, because the same name in different modules is legitimate.
- An unresolved type, or a `Field(default=..., alias=...)` inside `Attr`, gives a clear error.
- `insert()` validates the entity again before writing, in case it changed after it was created.
- `delete()`, `explain()` and `contract_metadata()` were added.

One known detail remains: redefining an inherited field in a subclass works, but Pydantic emits the warning "shadows an
attribute in parent".
