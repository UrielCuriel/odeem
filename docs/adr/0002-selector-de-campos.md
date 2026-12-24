# ADR-0002 — Selector de campos

- Estado: propuesto
- Fecha: 2026-12-24
- Evidencia: [P0-RESULTS.md](../research/P0-RESULTS.md), R1

## Contexto

Las consultas necesitan referencias de campo que los analizadores entiendan, sin plugin, sin generación
de código y sin escribir cada campo dos veces. Con una anotación normal (`title: str`), `Note.title` es
`str` para el analizador y no hay forma de saber que se trata de un campo.

## Decisión

Declarar los campos con un descriptor de acceso dual:

```python
class Note(Model, collection="notes"):
    title: Attr[Annotated[str, Field(max_length=40)]]
    views: Attr[int] = default(0)
```

`Note.title` es `FieldRef[Note, str]` y `note.title` es `str`. Los operadores son métodos (`eq`, `gt`,
`in_`). Un subdocumento se recorre con `Note.author.at(Author.name)`.

## Consecuencias

- El modelo sigue siendo Pydantic en validación, serialización y JSON Schema, y no se usa su metaclase
  interna. El patrón es el de `Mapped[T]` en SQLAlchemy.
- Un campo de otro modelo es un error estático, no sólo de ejecución.
- La declaración es más ruidosa que `title: str`, y un default se escribe `default(0)`.
- Un campo declarado sin `Attr` funciona en ejecución, pero pierde la referencia tipada.

## Alternativas

- `fields(Note)` con `col(n.title)`: conserva `title: str`, pero no detecta estáticamente campos de otro
  modelo ni atraviesa subdocumentos opcionales. Es la opción de repuesto si `Attr` no convence.
- `Note.title == "x"`: devuelve `bool` para el analizador; detectar un valor incompatible depende de cada
  herramienta y de su modo estricto.
