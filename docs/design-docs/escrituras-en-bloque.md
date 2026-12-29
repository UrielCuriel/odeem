---
title: Escrituras en bloque
description: "insert_many() y save_many(): muchas escrituras en un envío"
author: Claude, para Uriel
created: 2026-12-28
updated: 2026-12-29
status: Implemented
tags:
  - escrituras
---

# Escrituras en bloque

- Aprobado por Uriel (2026-12-29)
- Evidencia: `packages/odeem/tests/test_bulk.py`, contra MongoDB 6, 7 y 8

## Decisión

```python
notes = await Note.insert_many([NoteCreate(title="a"), NoteCreate(title="b")])
for note in notes:
    note.title += "!"
await Note.save_many(notes)   # cuántas tenían cambios
```

**`insert_many()`** hace con muchos documentos lo mismo que `insert()` con uno.

- Acepta contratos o entidades y devuelve las entidades guardadas, en el mismo orden y listas para `save()`.
- Los campos administrados se rellenan igual. Todos los documentos de una llamada comparten la misma fecha.
- Los valores internos que se pasan por nombre valen para todos los contratos.
- Valida todos los documentos antes de enviar ninguno.

**`save_many()`** hace con muchas entidades lo mismo que `save()` con una ([ADR-0010](../adr/0010-guardado-por-instancia-y-revision.md)):
envía sólo lo que cambió, comprueba la revisión y nunca hace upsert.

- Valida todas las entidades antes de enviar ninguna.
- Rechaza dos entidades con cambios y la misma identidad: una pisaría a la otra.
- En MongoDB 8 usa el comando `bulkWrite`, que dice qué escrituras encontraron su documento. Las versiones anteriores
  sólo dan el total, así que no se sabría de quién es un conflicto. Con ellas se envía una escritura por entidad: el
  resultado es el mismo, sin la mejora de velocidad.

**Rechazos parciales.** Un índice único puede rechazar unos documentos y aceptar otros, y una revisión puede no
coincidir. Se intentan todos y, si falla
alguno, se lanza `PartialWriteError`:

- `written` tiene las entidades que sí se guardaron.
- `failed` tiene el error de cada una de las demás según su posición. Es el mismo que daría `insert()` o `save()`, pero sin el
  documento, que PyMongo incluye.

Dentro de `transaction()`, MongoDB aborta todo con el primer error. Entonces `written` está vacío.

## Alternativas

- **Parar en el primer error (`ordered=True`), como PyMongo:** no dice nada de los documentos siguientes y obliga a
  repetir la llamada una vez por cada fallo.
- **Dejar pasar `BulkWriteError` de PyMongo:** su texto incluye los documentos completos, y no da las entidades
  guardadas.
- **Devolver un resultado con los errores dentro:** quien no lo mire pierde documentos sin enterarse.

- **En MongoDB 7 y anteriores, agrupar y averiguar después qué falló:** si otro proceso escribe entre medias, una
  escritura aplicada no se distingue de un conflicto, y repetirla podría aplicarla dos veces.

## Consecuencias

- `insert_many` y `save_many` pasan a ser nombres reservados en un `Model`.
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

| Guardar un campo cambiado | | PyMongo `bulk_write` | `save_many()` | Beanie 2.4.0, `BulkWriter` | `save()` uno a uno |
| --- | --- | --- | --- | --- | --- |
| 1000 pequeños | CPU, ms | 4,1 | 87 | 232 | 649 |
| | Total, ms | 34 | 126 | 268 | 1681 |
| 10 pequeños | CPU, ms | 0,6 | 2,0 | 2,5 | 6,7 |
| | Total, ms | 2,7 | 4,7 | 5,0 | 16,3 |

PyMongo envía aquí un campo que el código ya sabe que cambió, sin validar ni detectar nada. Beanie usa
`use_state_management` y no avisa si una escritura no encuentra su documento.
