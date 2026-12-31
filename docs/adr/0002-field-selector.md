# ADR-0002: Field selector

- Status: accepted by Uriel (2026-12-24)
- Date: 2026-12-24
- Evidence: [P0-RESULTS.md](../research/P0-RESULTS.md), R1

## Context

Queries need field references that type checkers understand, with no plugin, no code generation and without writing each
field twice. With a normal annotation (`title: str`), `Note.title` is `str` for the checker, and there is no way to know
that it is a field.

## Decision

Declare fields with a dual-access descriptor:

```python
class Note(Model, collection="notes"):
    title: Attr[Annotated[str, Field(max_length=40)]]
    views: Attr[int] = default(0)
```

`Note.title` is `FieldRef[Note, str]` and `note.title` is `str`. Operators are methods (`eq`, `gt`, `in_`). An embedded
document is traversed with `Note.author.at(Author.name)`.

## Consequences

- The model is still Pydantic for validation, serialization and JSON Schema, and its internal metaclass is not used. The
  pattern is that of `Mapped[T]` in SQLAlchemy.
- A field of another model is a static error, not only a runtime one.
- The declaration is noisier than `title: str`, and a default is written `default(0)`.
- A field declared without `Attr` works at runtime, but loses the typed reference.

## Alternatives

- `fields(Note)` with `col(n.title)`: keeps `title: str`, but does not statically detect fields of another model, nor
  traverse optional embedded documents. Rejected.
- `Note.title == "x"`: returns `bool` for the checker; detecting an incompatible value depends on each tool and its
  strict mode.
