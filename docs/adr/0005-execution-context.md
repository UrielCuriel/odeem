# ADR-0005: Execution context

- Status: accepted by Uriel (2026-12-24)
- Date: 2026-12-24
- Evidence: [P0-RESULTS.md](../research/P0-RESULTS.md), R3

## Decision

- `OdeemContext` only holds the database. Each activation creates a `Scope` with its validity, its task and, if there is
  one, its session; that object is the value of the `ContextVar`.
- The target is resolved when the operation runs. Without a scope there is an error; a default database is never chosen.
- On exit, new operations are refused, cursors are closed, work in progress is awaited and the previous scope is restored.
  If the block ends with an error, nothing is awaited.
- A transaction belongs to the task that opens it. Other tasks, another context and nesting are rejected. The topology is
  checked before writing.
- `using=db` only makes up for the lack of a scope.
- There are two ways to activate: `async with db:` and `async with db.scope():`. The second is single-use, and closes
  correctly even if the exit happens in another task.
- The class is called `OdeemContext` so that it is not confused with `contextvars.Context`, or with the `Context` of other
  libraries, such as Typer.

## Consequences

- The same `OdeemContext` can be active in many tasks at once.
- Generators and dependencies with `yield` must use `db.scope()`.

## Accepted risk

An asynchronous generator that activates a context leaves it visible to its caller while it is suspended. This is a
property of `ContextVar` in Python. When the generator closes, the scope is invalidated.
