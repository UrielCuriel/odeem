# ADR-0012 — Paginación por cursor

- Estado: propuesto, pendiente de Uriel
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
- `compile_page()` muestra el comando sin conexión.

## El cursor viene del cliente

- Sus valores nunca actúan como operadores. Uno dañado, o de otro orden, falla con `InvalidCursorError`.
- No está firmado ni cifrado: quien lo recibe puede leer y cambiar los valores de orden, aunque no el filtro.
  Por eso no se puede ordenar una página por un campo `Internal()`.
- No recuerda el filtro. Cambiarlo entre páginas continúa desde la misma posición con el filtro nuevo.

## Consecuencias

- Si el valor de orden de un documento cambia entre dos páginas, ese documento puede repetirse o faltar.
- Sólo se avanza; no hay página anterior ni salto a la página N.
- Conviene un índice que termine en `_id` con el mismo orden. No se ha medido el rendimiento.
