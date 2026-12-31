# ADR-0015 — Escrituras en bloque

- Estado: aceptado por Uriel (2026-12-29)
- Fecha: 2026-12-28
- Evidencia: `packages/odeem/tests/test_bulk.py`, contra MongoDB 7 y 8

## Decisión

```python
notes = await Note.insert_many([NoteCreate(title="a"), NoteCreate(title="b")])
```

**`insert_many()`** hace con muchos documentos lo mismo que `insert()` con uno.

- Acepta contratos o entidades y devuelve las entidades guardadas, en el mismo orden y listas para `save()`.
- Los campos administrados se rellenan igual. Todos los documentos de una llamada comparten la misma fecha.
- Los valores internos que se pasan por nombre valen para todos los contratos.
- Valida todos los documentos antes de enviar ninguno.

**Rechazos parciales.** Un índice único puede rechazar unos documentos y aceptar otros. Se intentan todos y, si falla
alguno, se lanza `PartialWriteError`:

- `written` tiene las entidades que sí se guardaron.
- `failed` tiene el error de cada una de las demás según su posición. Es el mismo que daría `insert()`, pero sin el
  documento, que PyMongo incluye.

Dentro de `transaction()`, MongoDB aborta todo con el primer error. Entonces `written` está vacío.

## Alternativas

- **Parar en el primer error (`ordered=True`), como PyMongo:** no dice nada de los documentos siguientes y obliga a
  repetir la llamada una vez por cada fallo.
- **Dejar pasar `BulkWriteError` de PyMongo:** su texto incluye los documentos completos, y no da las entidades
  guardadas.
- **Devolver un resultado con los errores dentro:** quien no lo mire pierde documentos sin enterarse.

## Consecuencias

- `insert_many` pasa a ser un nombre reservado en un `Model`.
- Si se corta la conexión se lanza el error del driver. Puede haberse guardado una parte, y no se sabe cuál.
- Todas las entidades están en memoria a la vez. No hay división en lotes: la decide quien llama.
- No hay upsert. Necesita definir cómo se combinan la creación y el cambio, así que irá en su propia decisión.

## Rendimiento

Medianas por llamada, turnando las variantes, con el servidor en la misma máquina. Entre paréntesis, las veces que
supone sobre PyMongo con un modelo Pydantic escrito a mano, que no devuelve entidades.

| Insertar | | PyMongo + Pydantic | Odeem | Beanie 2.4.0 |
| --- | --- | --- | --- | --- |
| 1000 pequeños | CPU, ms | 12,1 | 32,5 (2,7) | 45,7 (3,8) |
| | Total, ms | 19,8 | 39,1 | 53,0 |
| 10 pequeños | CPU, ms | 0,73 | 1,03 (1,4) | 1,23 (1,7) |
| | Total, ms | 1,71 | 2,06 | 2,33 |
| 100 con 50 embebidos | CPU, ms | 8,2 | 30,2 (3,7) | 35,8 (4,4) |
| | Total, ms | 12,6 | 33,6 | 39,9 |

Insertar esos 1000 documentos uno a uno con `insert()` tarda unos 1300 ms.
