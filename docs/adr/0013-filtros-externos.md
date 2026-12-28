# ADR-0013 — Filtros externos

- Estado: propuesto, salvo el paquete separado, que decidió Uriel (2026-12-28)
- Fecha: 2026-12-28
- Evidencia: `packages/odeem-filters/tests/test_filters.py`, contra MongoDB 8 y FastAPI 0.115 a 0.168 (A16 y A17)

## Decisión

Los filtros que puede usar un cliente se declaran en una clase, igual que los contratos:

```python
class NoteFilters(PagedFilters[Note]):
    title: str = filter_by(Note.title.eq)
    since: datetime = filter_by(Note.created_at.gte)
    author: list[str] = filter_by(Note.author.in_, max_values=20)
    sort: str = sort_by(Note.created_at.desc(), Note.title.asc())

@app.get("/notes")
async def notes(filters: Annotated[NoteFilters, Query()]) -> Page[NoteSummary]:
    mine = Note.find().where(Note.owner.eq(user.id)).select(NoteSummary)
    return await filters.page(mine)
```

- Cada parámetro es una condición concreta. No hay una sintaxis de operadores que el cliente pueda combinar, como
  `title__regex`, así que no hace falta otra lista de rutas y operadores permitidos.
- El texto se convierte según el tipo del campo: `"123"` sigue siendo texto en un `str` y es un número en un `int`.
  Las restricciones del modelo no se aplican al valor buscado; las que declare el parámetro, sí.
- Se rechaza al declarar la clase: un campo interno (filtrar u ordenar por él revela su valor), un tipo distinto del
  campo, un submodelo entero y un parámetro que no tendría efecto.
- Se rechaza al validar la petición: un parámetro no declarado, una fecha sin zona horaria, un número que no cabe en
  BSON y más de `max_values` valores en `in_` (100 si no se indica).
- `sort_by()` enumera los órdenes permitidos, y el primero es el predeterminado. Conviene que cada uno tenga índice.
- `apply()` añade las condiciones con `$and`: nunca amplían lo que la consulta ya restringe.
- La proyección y las referencias no son parámetros. Las decide la aplicación con `select()` y `load_refs()`.

**Es un paquete aparte, `odeem-filters`** (módulo `odeem_filters`), porque no todo el mundo va a usarlo. No depende de
FastAPI: `Filters` es un modelo Pydantic, y también sirve para un cuerpo JSON o con otro framework.

## Consecuencias

- El paquete usa módulos de `odeem` que aún no son API estable, como `odeem.meta`. Por eso exige `odeem<0.2`, y los
  dos se prueban juntos en el mismo repositorio.
- Filtro, orden y página van en la misma clase, porque FastAPI (desde 0.160) aplica el rechazo de parámetros
  desconocidos a toda la consulta. Otro parámetro de la URL se declara en ella con `NotPersisted()`.
- No hay `or` entre parámetros, texto parcial ni expresiones regulares. La aplicación puede añadirlos a la consulta.
- Pyright detecta un tipo incorrecto. ty no lo detecta, y falla al definir la clase. mypy pide `str | None` para
  filtrar por un campo que admite `None`.

## Rendimiento

Quien no declara filtros no paga nada. Validar y compilar una petición, comparado con un modelo Pydantic y los `if`
escritos a mano, en microsegundos (mínimo de 7 series de 5000):

| Petición | A mano | `PagedFilters` |
| --- | --- | --- |
| Cuatro filtros y orden | 22,5 | 20,4 |
| Sin parámetros | 5,9 | 8,8 |
