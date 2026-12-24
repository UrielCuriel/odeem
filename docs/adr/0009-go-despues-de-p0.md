# ADR-0009 — Go después de P0

- Estado: aceptado por Uriel (2026-12-24)
- Evidencia: [P0-RESULTS.md](../research/P0-RESULTS.md) y `docs/research/R0-COMPARATIVA.md`

## Decisión

Se construye Odeem como ODM independiente, limitado a P1 y P2 hasta el primer release. Es el R4 de
[RESEARCH.md](../RESEARCH.md).

## Motivo

Los cuatro gates pasan. Ninguna biblioteca probada reúne contratos derivados del modelo, selector de campos
tipado y un contexto que se resuelve al ejecutar y falla si no existe.

## Alternativas

- **Una capa pequeña** (unas 64 líneas sobre PyMongo y Pydantic): mucho menos mantenimiento, pero sin tipado
  estático, validación de filtros, detección de conflictos ni vigencia del ámbito.
- **No construirlo:** descartado por la misma razón.

## Consecuencias

El código de `packages/odeem` pasa de prototipo a base del núcleo. Diff, `save()`, revisión, índices,
referencias e integraciones siguen fuera hasta P3 o después.
