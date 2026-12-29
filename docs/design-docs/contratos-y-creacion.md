---
title: Contratos y creación
description: "Clases derivadas de un modelo para recibir, devolver y crear datos"
author: Claude, para Uriel
created: 2026-12-24
updated: 2026-12-29
status: Implemented
tags:
  - contratos
---

# Contratos y creación

- Aprobado por Uriel (2026-12-24)
- Fecha: 2026-12-24
- Evidencia: [P0-RESULTS.md](../research/P0-RESULTS.md), R2

## Decisión

Un contrato es una clase que repite nombre y tipo, y hereda el resto:

```python
class NoteCreate(Contract[Note]):
    title: str

class NotePatch(Contract[Note]):
    title: str = omitted()
```

- Al definir la clase se comprueba que cada campo exista, que coincidan tipo y nulabilidad, y que no
  exponga campos internos, tampoco dentro de subdocumentos. `internal=True` abre los internos a propósito.
- Las restricciones y validadores escritos en `Annotated` se heredan. Un `@field_validator` del modelo no
  se puede trasladar con seguridad, así que el contrato se rechaza en vez de perderlo.
- `omitted()` hace opcional un campo sin volverlo nullable.
- `Note.insert(contrato, password_hash=...)` completa id y fechas, valida la entidad entera y la devuelve.
  Un contrato no puede aportar valores administrados.

## Consecuencias

- Los contratos son modelos Pydantic y FastAPI los usa sin adaptador.
- El nombre y el tipo se escriben dos veces; es lo que el análisis estático exige.
- Los contratos dinámicos (`Note.contract(...)`) sólo se validan en ejecución.

- Un modelo con `@model_validator` no admite actualizaciones parciales salvo con
  `without_model_validators()`, porque no se puede comprobar la invariante sin leer la entidad.
- El alias de un contrato (`Field(alias=...)`) es de la frontera, por ejemplo HTTP; el nombre en MongoDB
  se declara en el modelo con `BsonName`.
