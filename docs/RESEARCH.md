---
title: Odeem — Research & P0 Feasibility Plan
version: 0.1.0-draft
design_baseline: 0.4.0-draft
date: 2026-12-24
status: Planned
---

# Investigación y viabilidad de Odeem

Este es el plan de investigación, no un informe de resultados. No se ha ejecutado la comparación ni se han validado las APIs propuestas. La [referencia](REFERENCE.md) y el [diseño](DESIGN.md) establecen la línea base. Su propósito es decidir si tiene sentido construir un ODM independiente antes de empezar P1.

## 1. Pregunta de investigación

¿La combinación de metadatos públicos offline, contratos reutilizables, expresiones inspeccionables y contexto de ejecución delimitado aporta una mejora comprobable frente a un ODM existente o una extensión pequeña sobre PyMongo?

No buscar demostrar a priori que Odeem gana. Si otra solución satisface los casos con menos complejidad y mantenimiento, evaluar adoptarla o extenderla. El resultado puede ser abandonar, reformular o continuar.

## 2. Orden y entregables

1. **R0 — Benchmark funcional de alternativas:** inventario de APIs, licencias, compatibilidad y pruebas.
2. **R1 — Spike de tipado:** selector de campos, operadores y modelos Pydantic offline.
3. **R2 — Spike de contratos y creación:** clase declarada y forma dinámica, validación, FastAPI y ciclo de vida.
4. **R3 — Spike de contexto:** ámbito, using explícito, sesiones, tareas y streaming.
5. **R4 — Decisión:** ADRs, design docs y registro Go/No-Go; sólo entonces P1.

Las pruebas pueden vivir en un área aislada de investigación. No crear paquetes vacíos, núcleo de producción, workflows de release ni publicar distribuciones durante esta etapa. Mantener entorno reproducible mediante uv cuando se ejecuten los experimentos.

## 3. Alternativas a evaluar

| Candidato | Razón de inclusión | Estado |
| --- | --- | --- |
| Beanie 2.x | ODM de referencia con Pydantic, licencia permisiva en la rama histórica | Pendiente de verificar versión y licencia |
| Beanie 3.x | Dirección metadata/plataforma; comparar capacidades públicas y condiciones de uso | Pendiente; no portar código ni asumir equivalencia con 2.x |
| ODMantic | Enfoque de modelos y motor MongoDB | Pendiente |
| MongoEngine | ODM consolidado, contraste de ergonomía y modelo de consulta | Pendiente; marcar diferencias sync/async |
| LightODM | Alternativa mínima; comprobar costo real de extenderla | Pendiente |
| PyMongo + Pydantic | Baseline del driver y una capa propia pequeña | Pendiente |

Consultar documentación oficial, distribución versionada, licencia y repositorio autorizado. Si una biblioteca no funciona en Python 3.14, registrar instalación y compatibilidad por separado; probar, cuando sea posible, su versión soportada en entorno aislado sin confundirlo con la evaluación en 3.14. Las condiciones de licencia y API pública de cada versión se verificarán antes de ejecutar o distribuir pruebas; no copiar código restringido.

## 4. Fixture común

Usar entidades sintéticas, sin datos reales: Note (id, title, body, internal_tag, created_at, updated_at), Tag (id, label) y una referencia. Incluir alias BSON, una restricción de string, un subdocumento y un identificador personalizado. Para índices usar dos filtros parciales sintéticos y un caso de unicidad de texto cuya collation sea explícita.

MongoDB temporal real con dos bases independientes; para transacciones usar una topología compatible y una incompatible de prueba. Registrar versiones exactas de Python, uv, Pydantic, driver, ODM, MongoDB, SO, configuración de validación y analizadores. No presentar diferencias de latencia como benchmark si no se controlan las condiciones.

## 5. Matriz R0: comparación funcional

Los casos son iguales conceptualmente; no exigir la sintaxis de Odeem para aprobar. Cada resultado se clasifica como nativo, extensión documentada, workaround, no disponible o no verificado. Indicar esfuerzo y restricciones para la extensión en vez de reducirlo a sí/no.

| Caso | Prueba | Evidencia esperada |
| --- | --- | --- |
| R01 | Modelo completo válido/inválido sin MongoDB | Resultado y error reproducibles |
| R02 | Metadatos públicos offline: tipo, alias, índice, campo interno | API pública y salida |
| R03 | Contratos creación/patch/salida con restricciones compartidas | Tipos, validadores, exposición y OpenAPI |
| R04 | Mismo modelo en dos bases simultáneas | Aislamiento y ausencia de mutación de clase |
| R05 | Selector tipado existente/inexistente y valor incompatible | Diagnósticos de Pyright, ty, mypy |
| R06 | Inspección de filtro/update sin ejecutar | Comando y alias reproducibles |
| R07 | Dos sets encadenados y conflicto padre/hijo | BSON final, error o limitación |
| R08 | Cambios disjuntos de dos lectores; replace de campos desconocidos | Estado final y política |
| R09 | Índices parciales con mismas claves, opciones distintas | Catálogo real, conflicto si aplica |
| R10 | Fecha administrada por inserción/update y codificación submodelo | Valor BSON, comportamiento de raw |
| R11 | Referencia por id sin carga implícita | BSON y cantidad de consultas |
| R12 | Filtro/orden/proyección/conteo y alias | Resultados coherentes en datos estables |
| R13 | find_one_and_update, retorno antes/después, reclamación concurrente | Resultado y comando único |
| R14 | Transacción real, error si no soportada | Sesión, rollback y diagnóstico |
| R15 | Compatibilidad, licencia y extensión vía API pública | Fuente primaria, versión y costo estimado |

Para cada alternativa y caso, conservar un enlace a evidencia pública y, cuando la licencia lo permita, el script original de prueba, comandos, resultados observados y limitaciones. Registrar explícitamente los casos no probados. Un fallo aislado no prueba que una biblioteca sea inadecuada: evaluar una extensión delgada y documentar el costo de mantenerla.

## 6. R1: prototipo estático

Primario: Pyright con configuración estricta y fixtures positivas/negativas. Secundarios: ty y mypy; registrar diferencias y versiones, sin convertir los tres en promesas idénticas.

Comparar descriptor de acceso dual, namespace de campos, función fields(Model), campos declarados de forma explícita y alternativas con stubs optativos. Integrarlos con Pydantic usando APIs públicas. Evitar una segunda definición manual de cada campo; medir qué se repite.

| Caso | Resultado requerido |
| --- | --- |
| S01 | Una instancia Note devuelve el tipo normal del atributo |
| S02 | El selector reconocido permite comparación y set de valor correcto |
| S03 | Campo inexistente produce error estático |
| S04 | Valor incompatible produce error estático por método explícito |
| S05 | Campo de otro modelo se rechaza estáticamente si el selector lo permite y siempre en runtime |
| S06 | Validación Pydantic sigue funcionando sin DB, sin plugin exclusivo ni codegen obligatorio |
| S07 | Anidados, listas, referencias, inferencia de resultado y alias: documentar qué es viable y cuál es el fallback |

Los casos S01–S06 deben pasar para la API básica que pretende ser type-safe. S07 delimita alcance; no prometer inferencia universal. Usar pruebas de compilación estática que distingan errores esperados de fallos ajenos.

## 7. R2: contratos y ciclo de vida

Comparar clase declarada Contract[Note], clase Pydantic convencional con alias de tipo reutilizable y contrato dinámico runtime. Probar endpoint con parámetro declarado, OpenAPI, restricciones de campo, alias, validadores dependientes de campos ausentes, campos internos, extras, patch omitido vs null y tipado de respuesta. La construcción de una clase por llamada runtime no se contabiliza como inferencia.

Probar creación sin id/fechas en el contrato de entrada; entidad completa con id/fechas requeridos. Separar valores generados en cliente, administrados al insertar y datos de negocio explícitos. Validar que una inserción conceptual devuelva entidad completa, sin sentinel incompatible o falsa nulabilidad. Registrar el paso que exige P2 para comprobar una operación real del driver.

## 8. R3: contexto y concurrencia

- Activar, anidar, salir, excepción y cancelación; confirmar restauración.
- Misma base y bases distintas en tareas independientes; ningún token mutable compartido por contexto.
- Tarea hija creada dentro del ámbito, que opera dentro o después de su cierre; no aceptar ámbito expirado.
- gather/TaskGroup dentro de transacción: rechazar acceso de tareas hijas a la sesión propietaria y cambio de contexto.
- Activación por petición FastAPI comparada con lifespan y streaming; probar cierre temprano del generador y cancelación.
- using=db explícito sin ámbito: resolver en ámbito gestionado; conflicto con sesión activa, expiración y cursor no migrable.
- Probar el contrato de lectura/ejecución sin construir todavía un ODM completo. Las garantías del frame no reemplazan semántica o recursos del driver.

## 9. Gate de decisión R4 / P0

| Gate | Go si… | No-Go si… |
| --- | --- | --- |
| Alternativas | Se identifica al menos un conjunto de casos valiosos que una solución existente no cubre razonablemente con API pública/extensión pequeña | Una biblioteca o extensión menor satisface los casos y cuesta menos mantenerla |
| Tipado | S01–S06 pasan en Pyright; no codegen obligatorio, plugin exclusivo ni APIs privadas/inestables | No hay selector verificable, destruye ergonomía Pydantic o exige repetir todos los campos de forma manual |
| Contratos | Clase declarada tipable y usable en Pydantic/FastAPI, restricciones compartidas, selección positiva y forma de creación validable | No se puede reutilizar semántica sin perder seguridad o depender de magia incompatible |
| Contexto | Prototipo de ámbito/using confirma aislamiento, restauración y rechazo de vigencia/casos de sesión; riesgos pendientes acotados | Fugas no resueltas, sesión compartida o destino ambiguo sin controles viables |

Registrar Go, Replantear o No-Go con pruebas, alternativas y decisión motivada. Replantear exige cambiar la propuesta y repetir los casos críticos. No construir P1 porque simplemente exista un documento de resultados. Si Go, el primer release permanece limitado a P1–P2.

## 10. Formato de registro por experimento

```text
ID / fecha:
Candidato y versión:
Hipótesis:
Entorno y comandos:
Script/ruta/referencia:
Resultado esperado:
Resultado observado:
Estado (pass/fail/partial/not-run):
Limitación, alternativa o costo de extensión:
Decisión:
```

La investigación deberá producir una tabla comparativa con evidencia comprobable, matriz de tipado, resultados de contratos y contexto, ADRs de selector y contexto, diseño de contratos y creación y una decisión explícita. No se presupone que el proyecto vaya a continuar ni que las APIs ilustrativas sean implementables.
