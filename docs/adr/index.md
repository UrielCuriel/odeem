# Decisiones de arquitectura

Un ADR explica por qué la arquitectura de Odeem es como es: una elección que afecta a todo el proyecto y es difícil de
revertir. El diseño de cada función va en [`docs/design-docs/`](../design-docs/index.md).

Un ADR aceptado no se modifica. Si la decisión cambia, se escribe otro que lo reemplaza.

| ADR | Decisión |
| --- | --- |
| [0002](0002-selector-de-campos.md) | Los campos se declaran con `Attr[T]` |
| [0005](0005-contexto-de-ejecucion.md) | La base de datos se resuelve al ejecutar, sin una por defecto |
| [0007](0007-licencia-distribucion-y-compatibilidad.md) | Licencia, paquetes separados y versiones soportadas |
| [0009](0009-go-despues-de-p0.md) | Odeem es un ODM independiente, no una capa sobre otro |

## Números que ya no se usan

Estos describían funciones y ahora son design docs. Su contenido no ha cambiado, y sus números no se reutilizan.

| Antes | Ahora |
| --- | --- |
| 0003 | [Contratos y creación](../design-docs/contratos-y-creacion.md) |
| 0006 | [Índices](../design-docs/indices.md) |
| 0010 | [Guardado y revisión](../design-docs/guardado-y-revision.md) |
| 0011 | [Referencias](../design-docs/referencias.md) |
| 0012 | [Paginación](../design-docs/paginacion.md) |
| 0013 | [Filtros externos](../design-docs/filtros-externos.md) |
| 0014 | [Adaptadores](../design-docs/adaptadores.md) |
| 0015 | [Escrituras en bloque](../design-docs/escrituras-en-bloque.md) |
| 0016 | [Uniones discriminadas](../design-docs/uniones-discriminadas.md) |
| 0017 | [Herencia](../design-docs/herencia-en-una-coleccion.md) |
| 0018 | [Migraciones](../design-docs/migraciones.md) |

Los números 0001, 0004 y 0008 se reservaron y nunca se escribieron.
