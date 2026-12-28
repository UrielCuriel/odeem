# ADR-0013 — Filtros externos

- Estado: propuesto. Uriel decidió el paquete separado y que el formato sirva fuera de Python (2026-12-28)
- Fecha: 2026-12-28
- Evidencia: `packages/odeem-filters/tests/test_filters.py`, contra MongoDB 8 (A16 y A17)

## Contexto

La primera propuesta convertía cada condición en un parámetro de la URL (`?since=…`). Cada API inventaba sus nombres, y
no había `or`. Uriel la rechazó: un filtro externo es para clientes de fuera de Python y debe aprovechar el método
HTTP `QUERY` ([RFC 10008](https://datatracker.ietf.org/doc/rfc10008/)), que es seguro e idempotente como `GET` y lleva
cuerpo como `POST`. Como referencia señaló el [`where` de LoopBack](https://loopback.io/doc/en/lb2/Where-filter).

## Decisión

**El filtro es un documento JSON**, igual para cualquier API y cualquier lenguaje:

```http
QUERY /notes
Content-Type: application/json

{
  "where": {
    "open": true,
    "or": [
      {"title": {"in": ["Plan", "Notas"]}},
      {"created_at": {"gte": "2026-01-01T00:00:00Z"}}
    ]
  },
  "sort": ["-created_at"],
  "size": 20
}
```

La aplicación declara qué admite. El tipo de cada valor sale del modelo, así que no se repite:

```python
class NoteFilters(PagedFilters[Note]):
    open = filter_by(Note.open.eq)
    title = filter_by(Note.title.eq, Note.title.in_, max_values=20)
    created_at = filter_by(Note.created_at.gte, Note.created_at.lt)
    sort = sort_by(Note.created_at.desc(), Note.title.asc())
```

- Operadores: `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in` y `contains`. Grupos: `and`, `or` y `not`.
- `NoteFilters.model_json_schema()` describe el documento entero, con el tipo de cada operador. Sirve para generar
  clientes en otros lenguajes.
- `NoteFilters` es un modelo Pydantic: vale para el cuerpo de `QUERY` o de `POST` y con cualquier framework. En una
  URL, `where` es el mismo JSON como texto (`GET /notes?where={"open":true}&sort=-created_at`), sin una segunda
  sintaxis. Es la alternativa para lo que aún no admite `QUERY`.

**La aplicación pone los límites.**

- Al declarar la clase se rechaza un campo interno (filtrar u ordenar por él revela su valor), un submodelo entero y
  un nombre reservado.
- Al validar se rechaza un campo, operador u orden no declarado, una fecha sin zona horaria, un número que no cabe en
  BSON y un grupo vacío, que coincidiría con todo.
- `max_conditions` (20) y `max_depth` (3) limitan el documento, y `max_values` (100), la lista de `in`. Con
  `max_depth = 0` no hay grupos.
- `apply()` añade las condiciones con `$and`: nunca amplían lo que la consulta ya restringe.
- La proyección y las referencias no se piden. Las decide la aplicación con `select()` y `load_refs()`.

**Es un paquete aparte, `odeem-filters`**, porque no todo el mundo va a usarlo. No depende de ningún framework.

## Qué se toma de LoopBack

| LoopBack | Odeem | Motivo |
| --- | --- | --- |
| `where`, campo y operador | Igual | Es el modelo que se busca |
| `{"open": true}` para la igualdad | Igual | Es el caso más común |
| `and`, `or` | Igual, más `not` | Sin `not` haría falta un operador negado por cada uno |
| `where` como texto JSON en la URL | Igual | Su otra sintaxis, `filter[where][a][gt]=1`, pierde los tipos y limita las listas a 20 |
| `inq`, `neq` | `in`, `ne` | Los mismos nombres que en Python y en MongoDB |
| `between` | `gte` y `lte` | Es redundante |
| `like`, `ilike`, `regexp` | No | Un patrón del cliente puede recorrer toda la colección |
| `near` | No | El núcleo no tiene consultas geográficas |
| Cualquier campo del modelo | Sólo lo declarado | A17 y campos internos |

No es compatible con un cliente de LoopBack: sólo comparte la forma.

## Consecuencias

- Con `or`, MongoDB necesita un índice por cada rama. Quien no pueda permitirlo pone `max_depth = 0`.
- Filtro, orden y página van en la misma clase. Un parámetro propio de la aplicación se declara en ella con su tipo.
- El paquete usa módulos de `odeem` que aún no son API estable, como `odeem.meta`. Por eso exige `odeem<0.2`, y los
  dos se prueban juntos.
- Pyright, mypy y ty comprueban la declaración sin configuración extra. `filters.where` es un `dict`, sin tipo por
  campo: la aplicación lo aplica, no lo lee.

## Rendimiento

Quien no declara filtros no paga nada. Validar y compilar una petición, comparado con un modelo Pydantic plano y los
`if` escritos a mano, en microsegundos (mínimo de 7 series de 5000):

| Petición | A mano | `PagedFilters` |
| --- | --- | --- |
| Cuatro condiciones y orden | 22,5 | 24,3 |
| Documento vacío | 6,1 | 9,2 |

La diferencia es comprobar los límites y admitir grupos, que la versión a mano no hace.
