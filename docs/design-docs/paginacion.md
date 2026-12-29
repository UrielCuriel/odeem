---
title: Paginación por cursor
description: "page(), con orden total y un cursor que viene del cliente"
author: Claude, para Uriel
created: 2026-12-25
updated: 2026-12-29
status: Implemented
tags:
  - consultas
---

# Paginación por cursor

- Aprobado por Uriel (2026-12-28)
- Fecha: 2026-12-25
- Evidencia: `packages/odeem/tests/test_pages.py`, contra MongoDB 6 y 8 (A18)

## Decisión

```python
query = Note.find().where(Note.open.eq(True)).sort(Note.created_at.desc())
page = await query.page(20)
page = await query.page(20, page.next)   # None en la última
total = await query.count()              # mismo filtro
```

- Al orden pedido se le añade la identidad, para que sea total. Con `skip()` y `limit()` eso no ocurre: siguen
  disponibles, pero pueden repetir o saltar documentos.
- El cursor guarda los valores de orden del último documento, tal como están en MongoDB. La página siguiente
  empieza después de ellos, aunque ese documento ya no exista.
- `null`, las claves ausentes y `NaN` se ordenan igual que en el servidor.
- El orden sólo admite campos con un único tipo simple. Se rechazan listas, submodelos y uniones como
  `int | str`, porque MongoDB omitiría filas sin avisar.
- `compile_page()` muestra los comandos sin conexión.

## El cursor viene del cliente

- Sus valores nunca actúan como operadores. Uno dañado, o de otro orden, falla con `InvalidCursorError`.
- No está firmado ni cifrado: quien lo recibe puede leer y cambiar los valores de orden, aunque no el filtro.
  Por eso no se puede ordenar una página por un campo `Internal()`.
- No recuerda el filtro. Cambiarlo entre páginas continúa desde la misma posición con el filtro nuevo.

## Consecuencias

- Si el valor de orden de un documento cambia entre dos páginas, ese documento puede repetirse o faltar.
- Sólo se avanza; no hay página anterior ni salto a la página N.

## Rendimiento

Hace falta un índice con los campos del filtro, los del orden y `_id` al final. Con él, el coste no depende de la
posición. Medianas en ms de una página de 20 sobre 200 000 documentos, con el servidor en la misma máquina:

| Orden | Posición | `page()` | `skip()` y `limit()` |
| --- | --- | --- | --- |
| Fecha descendente | 0 | 0,93 | 0,84 |
| Fecha descendente | 100 000 | 1,07 | 27,4 |
| Fecha descendente | 185 000 | 1,05 | 49,2 |
| Número con `null`, descendente | 100 000 | 1,12 | 35,4 |
| Número y fecha, ascendente | 185 000 | 1,29 | 53,0 |

En la primera página, `page()` cuesta unas décimas más por el cursor y el documento extra.

La primera versión buscaba los `null` dentro del mismo `$or`. MongoDB ordenaba entonces todo lo que quedaba: 241 ms
en la posición 100 000. Ahora los `null` van en otra consulta, que sólo se envía cuando la página no se llena, así
que puede haber más de un comando al final del recorrido. Una prueba fija que una página lee sólo los documentos
que devuelve.
