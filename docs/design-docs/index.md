---
title: Design docs de Odeem
description: Diseño de cada función, aprobado antes de escribir su código
author: Claude, para Uriel
created: 2026-12-29
updated: 2026-12-29
status: Implemented
tags:
  - proceso
---

# Design docs

Cada función empieza aquí. El orden es siempre el mismo:

1. Un pull request que sólo contiene el design doc, con `status: In Review`.
2. El mantenedor lo aprueba y pasa a `Ready for Implementation`. Hasta entonces no se escribe código.
3. El pull request con el código lo pasa a `Implemented`.

El diseño general está en [DESIGN.md](../DESIGN.md). Las decisiones de arquitectura, que afectan a todo el proyecto y son
difíciles de revertir, van en [`docs/adr/`](../adr/index.md).

| Design doc | Estado |
| --- | --- |
| [Contratos y creación](contratos-y-creacion.md) | Implemented |
| [Índices declarados e inspección](indices.md) | Implemented |
| [Guardado por instancia y revisión](guardado-y-revision.md) | Implemented |
| [Referencias explícitas](referencias.md) | Implemented |
| [Paginación por cursor](paginacion.md) | Implemented |
| [Filtros externos](filtros-externos.md) | Implemented |
| [Adaptadores para frameworks](adaptadores.md) | Implemented |
| [Escrituras en bloque](escrituras-en-bloque.md) | Implemented |
| [Uniones discriminadas de submodelos](uniones-discriminadas.md) | Implemented |
| [Herencia en una misma colección](herencia-en-una-coleccion.md) | Implemented |
| [Migraciones de datos y seeds](migraciones.md) | In Review: falta aprobar los seeds |
