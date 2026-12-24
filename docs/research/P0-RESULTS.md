---
title: Odeem — Resultados del spike P0 (R1, R2 y R3)
date: 2026-12-24
status: Proposed
design_baseline: 0.4.0-draft
---

# Resultados del spike P0

Los gates de tipado, contratos y contexto de [RESEARCH.md](../RESEARCH.md) §9 pasan con el prototipo de
`packages/odeem`. Uriel decidió **Go**
([ADR-0009](../adr/0009-go-despues-de-p0.md)). Este documento describe P0; lo que cambió después está al
final.

| Gate | Resultado | Condición o límite |
| --- | --- | --- |
| Tipado (R1) | Pasa S01–S07 en Pyright estricto | Los campos se declaran `title: Attr[str]`, no `title: str` |
| Contratos (R2) | Pasa | Un `@field_validator` del modelo no se hereda: se rechaza con un error |
| Contexto (R3) | Pasa | Un generador que activa un contexto lo deja visible a su llamador mientras está suspendido |
| Alternativas (R0) | Evaluado aparte, en `R0-COMPARATIVA.md` | Go en R4 |

## Entorno

Python 3.14.6, Pydantic 2.14.4, PyMongo 4.20.3, FastAPI 0.168.4, MongoDB 8.3.18 (un replica set de un
nodo y un servidor suelto), Pyright 1.1.414 en modo estricto, mypy 2.5.0 `--strict`, ty 1.5.0, uv
0.11.32, Ubuntu 24.04. Las versiones exactas de las dependencias están en `uv.lock`. No se probaron
otras versiones de MongoDB, Pydantic o PyMongo, ni un clúster fragmentado.

```bash
docker run -d --name odeem-rs -p 127.0.0.1:27117:27017 mongo:8 --replSet rs0 --bind_ip_all
docker exec odeem-rs mongosh --quiet --eval \
  'rs.initiate({_id:"rs0",members:[{_id:0,host:"localhost:27017"}]})'
docker run -d --name odeem-sa -p 127.0.0.1:27118:27017 mongo:8
export ODEEM_MONGO_RS='mongodb://127.0.0.1:27117/?directConnection=true'
export ODEEM_MONGO_STANDALONE='mongodb://127.0.0.1:27118'

uv sync --all-packages --locked
uv run pytest                                     # sin las variables omite las de MongoDB
uv run python research/p0/typing/run.py --strict  # matriz de tipado
uv run python research/p0/demo.py                 # recorrido completo
```

## R1 — Selector de campos

Se compararon tres candidatos. Cada caso es una línea que debe pasar o fallar; un error en otra línea
cuenta como fallo, para que un caso negativo no se apruebe por un error ajeno.

| Caso | A: `Attr[T]` | B: `fields(Note)` + `col()` | C: `Note.title == x` (control) |
| --- | --- | --- | --- |
| S01 valor en la instancia | Pasa en los tres | Pasa en los tres | No probado |
| S02 selector y valor correctos | Pasa en los tres | Pasa en los tres | Pasa en los tres |
| S03 campo inexistente | Pasa en los tres | Pasa en los tres | Pasa en los tres |
| S04 valor incompatible | Pasa en los tres | Pasa en los tres | Falla en ty; en Pyright y mypy depende del modo estricto |
| S05 campo de otro modelo | Pasa en los tres | Falla en los tres | Falla en los tres |
| S06 constructor | Pasa en los tres | No probado | No probado |
| S07 anidados, listas y nullable | Pasa en los tres | Falla al atravesar un subdocumento opcional | No probado |

"Los tres" son Pyright, mypy y ty. Las formas con plugin, stubs o un namespace escrito a mano no se
prototiparon: los criterios de P0 las excluyen como requisito.

Se elige A ([ADR-0002](../adr/0002-selector-de-campos.md), aceptado). B conserva las anotaciones normales de
Pydantic, que es su ventaja real, pero no distingue el modelo al que pertenece un campo.

En A, ty no detecta que se inserte un contrato de otro modelo (`Note.insert(OtherCreate(...))`).
Pyright y mypy sí, y en ejecución se rechaza siempre.

## R2 — Contratos y creación

| Comprobación | Resultado |
| --- | --- |
| La clase declarada repite nombre y tipo, y hereda restricciones y validadores de `Annotated` | Pasa |
| Campo inexistente, tipo o nulabilidad distintos, o campo interno | Error al definir la clase |
| Subdocumento con campos internos | Error; exige un `Contract` anidado |
| Patch: omitido frente a `null` | Pasa con `title: str = omitted()`, sin volver nullable el campo |
| Contrato dinámico `Note.contract(...)` | Valida en ejecución; sin inferencia estática de campos |
| FastAPI: entrada, `response_model`, 422 y OpenAPI | Pasa; los campos internos no aparecen en el esquema |
| Creación sin id ni fechas, que devuelve la entidad completa | Pasa, offline y contra MongoDB |

Límites:

- Los validadores de modelo (`@model_validator`) se ejecutan al insertar, con la entidad completa, pero
  **no en una actualización parcial**. Falta decidir si `update()` debe avisarlo o rechazarlo.
- Leer un campo omitido lanza `AttributeError`, aunque el analizador lo vea como `str`.
- Dos contratos con el mismo nombre y forma distinta todavía no producen un error (DESIGN.md §6.1).
- `metadata()` lee `__pydantic_decorators__`. Pydantic lo documenta en `BaseModel`, pero su tipo está en
  un módulo interno, así que es el punto más frágil ante versiones nuevas.

## R3 — Contexto y concurrencia

| Comprobación, contra MongoDB real | Resultado |
| --- | --- |
| Sin contexto, toda operación falla antes de llegar al driver | Pasa |
| Una consulta construida en un ámbito usa el ámbito en que se ejecuta | Pasa |
| Restauración tras salida normal, excepción y cancelación | Pasa |
| Veinte tareas con el mismo `OdeemContext`, dos bases y anidamiento | Pasa |
| Una tarea hija opera dentro del bloque y recibe `ExpiredContextError` después | Pasa |
| Salir del bloque espera las operaciones en curso | Pasa |
| `using=` suple la falta de ámbito, pero no lo contradice ni revive uno expirado | Pasa |
| Transacción: commit, rollback por error y por cancelación | Pasa |
| `gather` o `TaskGroup` dentro de una transacción | Se rechaza |
| Servidor sin transacciones | Error antes de escribir |
| Cursor: cierre anticipado, cierre con el ámbito y no migra a otro | Pasa |
| FastAPI: activación por petición y `StreamingResponse` | Pasa |

Dos hallazgos que cambian el diseño ([ADR-0005](../adr/0005-contexto-de-ejecucion.md)):

1. `async with db:` no puede cerrarse bien desde otra tarea, porque `db` es compartido y no sabe qué
   activación termina. Ocurre con generadores abandonados. Se detecta con un error y se añade
   `async with db.scope():`, de un solo uso, que sí se cierra desde cualquier tarea.
2. Python no aísla un `ContextVar` dentro de un generador asíncrono. Si un generador activa un contexto,
   quien lo consume también lo ve entre un `yield` y el siguiente. FastAPI depende de ese mismo
   comportamiento para sus dependencias con `yield`, así que no se puede prohibir. Los cursores de Odeem
   (`query.stream()`) no activan nada y no tienen el problema.

## Lo que el prototipo adelanta de P2

R3 necesitaba operaciones reales, por lo que hay una versión mínima de codec, consultas, inserción,
actualización y `find_one_and_update`. Cubre A03, A04, A08, A09, A13, A14, A21–A26 y A32–A36 en los casos
probados, pero es código de prototipo.

No incluye: borrado, `save()`, diff, revisión optimista, índices reales, `Ref[T]`, agregaciones, upsert ni
`replace()`. `UniqueIndex` se lee como metadato y no crea nada. Las claves desconocidas de un documento se
ignoran al leer y se conservan al actualizar.

A28 se cumple. La wheel también se instaló e importó en un entorno limpio, sin FastAPI; la sdist se
construyó, pero no se probó instalada (A29).

## Resuelto en P1 y P2

- `update()` rechaza un modelo con `@model_validator`, salvo que se pida `without_model_validators()`.
- Dos contratos dinámicos del mismo modelo con igual nombre y distinta forma dan error. En las clases
  declaradas no se comprueba, porque el mismo nombre en módulos distintos es legítimo.
- Un tipo sin resolver, o un `Field(default=..., alias=...)` dentro de `Attr`, da un error claro.
- `insert()` vuelve a validar la entidad antes de escribir, por si cambió después de crearse.
- Se añadieron `delete()`, `explain()` y `contract_metadata()`.

Queda un detalle conocido: redefinir en una subclase un campo heredado funciona, pero Pydantic emite el
aviso "shadows an attribute in parent".
