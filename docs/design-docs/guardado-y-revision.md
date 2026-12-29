---
title: Guardado por instancia y revisión
description: "save(), replace() y control de concurrencia con Revision()"
author: Claude, para Uriel
created: 2026-12-25
updated: 2026-12-29
status: Implemented
tags:
  - escrituras
---

# Guardado por instancia y revisión

- Aprobado por Uriel (2026-12-25)
- Fecha: 2026-12-25
- Evidencia: `packages/odeem/tests/test_save.py`, contra MongoDB real (A05 y A06)

## Decisión

```python
note = await Note.find().where(Note.id.eq(note_id)).one()
note.title = "New"
await note.save()      # sólo lo que cambió
await note.replace()   # el documento completo
```

**`save()`** compara la entidad con lo que se leyó y envía un `$set` con los campos distintos.

- La unidad de cambio es el campo declarado. En un submodelo se compara campo a campo; una lista o un
  diccionario se escribe entero.
- Sólo funciona con instancias que vienen de `find()`, `insert()` o `one_and_return()`. Las demás no tienen
  con qué compararse y fallan con `NotLoadedError`.
- Antes de escribir se valida la entidad completa, incluidos los `@model_validator`.
- Nunca hace upsert. Si el documento ya no existe, falla con `NotFoundError`; si desapareció el submodelo que
  se iba a modificar, con `StaleDocumentError`.
- No borra claves. Asignar `None` guarda `null`; para quitar la clave está `update().unset()`.
- Si se aborta la transacción, la instancia vuelve a considerar pendientes sus cambios.

**`Revision()`** marca un entero administrado que sube en cada escritura: `save()`, `replace()` y `update()`.
Si la revisión guardada no es la leída, `save()` y `replace()` fallan con `RevisionConflictError`. No hay
reintentos. Con `default(0)` se puede añadir a una colección que ya tiene documentos.

**`replace()`** sobrescribe el documento, que debe existir. Conserva la fecha de creación guardada y admite
instancias construidas a mano, como en un `PUT`. Lee el documento, lo comprueba y lo reemplaza sólo si sigue
idéntico; son dos comandos.

**Claves que el modelo no declara.** `save()` y `replace()` fallan con `UnknownFieldsError` antes de borrarlas,
por ejemplo dentro de los elementos de una lista. `replace(drop_unknown=True)` lo permite a propósito.

## Un `@model_validator` exige revisión

Con `low <= high`, una escritura puede subir `low` mientras otra baja `high`. Cada una es válida por separado y
juntas rompen la regla. Por eso `save()` rechaza un modelo con `@model_validator` que no tenga `Revision()`.
Es el mismo criterio que siguen los [contratos](contratos-y-creacion.md) para `update()`.

## Alternativas

- **Escribir listas por índice:** si otro proceso inserta o quita un elemento, se modifica el equivocado.
- **Hacer obligatoria la revisión:** impediría guardar a la vez cambios en campos distintos.
- **Guardar el estado como campo o atributo privado de Pydantic:** cambiaría la igualdad entre entidades.

## Consecuencias

- `save` y `replace` pasan a ser nombres reservados en un `Model`.
- Cada entidad leída conserva el documento original en memoria. Comprobarlo añadió unos 3 µs a los 17 µs de
  decodificar y validar una nota de diez campos (medición local, sólo orientativa).
- Sin `Revision()`, si dos instancias cambian el mismo campo gana la última, sin aviso.
- Lo que se escribe con el driver crudo no sube la revisión.
- El estado no sobrevive a `pickle`; sí a `copy` y a `model_copy()`.
