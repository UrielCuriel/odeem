---
title: Odeem — R0, comparación con ODMs existentes
date: 2026-12-24
design_baseline: 0.4.0-draft
status: Completado, pendiente de revisión
---

# R0: comparación de Odeem con los ODMs existentes

## 1. Conclusión

**Gate de alternativas: Go.** Recomendé continuar con P1 y P2, sin ampliar ese alcance, y Uriel lo aprobó el 2026-12-24.

- Ninguna biblioteca probada ofrece a la vez contratos derivados del modelo, un selector de campos con tipos comprobables y un contexto que se resuelve al ejecutar y falla si no existe. Ese conjunto es el hueco de Odeem.
- El [prototipo P0](https://github.com/UrielCuriel/odeem/pull/1) cubre ese hueco. Lo pasé por el mismo arnés que a las demás: es el único que detectó todos los errores de tipo en Pyright, mypy y ty.
- Buena parte de lo demás ya existe. Beanie 3 trae modelos sin conexión, bloques por base, diff y revisión optimista. Mongoz trae plan de índices, consultas inmutables y parches validados.
- Una capa propia de 64 líneas sobre PyMongo y Pydantic resuelve contexto, alias, contratos dinámicos, modificación atómica y sesión ambiental. No da tipado estático, validación de valores en filtros, detección de conflictos ni vigencia del ámbito.

El valor de Odeem está en esas cuatro cosas. El prototipo ocupa unas 1750 líneas para darlas, y declara los campos como `title: Attr[str]` en vez de `title: str`. Uriel aceptó esa forma de declarar los campos el 2026-12-24. Si más adelante el resto del coste no compensa, la alternativa razonable es la capa pequeña, no otro ODM.

**Sobre Beanie:** la rama 2.x sigue siendo Apache-2.0, pero declara Python `<3.14`. La 3.x cambió a Business Source License 1.1 y [no acepta pull requests externos](https://github.com/BeaniePlatform/beanie/blob/main/CONTRIBUTING.md). Contribuir las mejoras a Beanie 3 ya no es una vía.

## 2. Qué se comparó y cómo

Los criterios salen de los problemas descritos en [REFERENCE.md §2](../REFERENCE.md) y de los casos R01 a R15 de [RESEARCH.md §5](../RESEARCH.md). Cada caso se ejecutó contra MongoDB 9.0.9 real, en replica set y standalone, registrando los comandos que el driver envía. El código y la salida sin editar están en [research/r0](../../research/r0/README.md).

| Candidato | Versión | Publicada | Licencia | Python declarado | Driver | API |
| --- | --- | --- | --- | --- | --- | --- |
| Beanie 2 | [2.2.1](https://pypi.org/project/beanie/2.2.1/) | 2026-12-23 | Apache-2.0 | `>=3.10,<3.14` | PyMongo Async | async |
| Beanie 3 | [3.0.0b2](https://github.com/BeaniePlatform/beanie) | 2026-12-24 | **BUSL-1.1** | `>=3.11,<3.16` | PyMongo Async y sync | async y sync |
| ODMantic | [1.1.0](https://pypi.org/project/odmantic/) | 2026-01-24 | ISC | `>=3.8` | Motor | async y sync |
| MongoEngine | [0.29.3](https://pypi.org/project/mongoengine/) | 2026-03-10 | MIT | `>=3.7` | PyMongo | sync |
| LightODM | [0.2.0](https://pypi.org/project/lightodm/) | 2026-02 | Apache-2.0 | 3.8 a 3.12 en clasificadores | Motor y PyMongo | async y sync |
| Mongoz | [0.15.0](https://pypi.org/project/mongoz/) | 2026-09-04 | BSD de 3 cláusulas | `>=3.10` | PyMongo Async | async |
| PyMongo + Pydantic | [4.20.3](https://pypi.org/project/pymongo/) y 2.14.4 | 2026-12-10 | Apache-2.0 y MIT | `>=3.11` y `>=3.10` | propio | async y sync |

La columna **Odeem P0** es el prototipo en el commit `06b987f` del [PR 1](https://github.com/UrielCuriel/odeem/pull/1), no una versión publicada.

Mongoz no estaba en el plan. Lo añadí porque es activo, usa PyMongo Async y Pydantic, y su diseño es de los más cercanos a Odeem.

Quedaron fuera, sin probar: uMongo 4.0.0 (basado en marshmallow), Django MongoDB Backend (exige Django), Bunnet y PyMODM (sin versiones desde 2024 y 2020) y Redis OM (otra base de datos).

**Notas de compatibilidad**

- Beanie 2.2.1 dio los mismos resultados en 3.14.6 que en 3.13.18 en estos casos, pero su metadata excluye 3.14, así que no tiene soporte declarado. `uv` lo instala en 3.14 sin quejarse, porque no aplica el límite superior.
- ODMantic y LightODM dependen de Motor, [marcado como obsoleto desde el 14 de mayo de 2026](https://www.mongodb.com/docs/languages/python/pymongo-driver/reference/migration/). En ODMantic la migración está pedida en el [issue 516](https://github.com/art049/odmantic/issues/516), que sigue abierto.
- MongoEngine no tiene API async. Está pedida en el [issue 2902](https://github.com/MongoEngine/mongoengine/issues/2902).

## 3. Matriz de resultados

**N** nativo · **E** extensión pequeña con API pública · **W** workaround · **✗** no disponible · **?** no verificado · **⚠** falla en silencio o con un efecto inesperado (detalle en §4)

| Caso | Beanie 2 | Beanie 3 | ODMantic | MongoEngine | LightODM | Mongoz | PyMongo + capa | Odeem P0 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| R01 Modelo sin conexión | ✗ | N, salvo con `Link` | N | N, valida al llamar `validate()` | N | N, con un `Registry` | N | N |
| R02 Metadatos sin conexión | W | W | N parcial | W, atributos `_` | W | N parcial | E | N |
| R03 Contratos derivados | ✗ ⚠ | ✗ ⚠ | ✗ | ✗ | ✗ ⚠ | ? | E, sin tipo estático | N |
| R04 Dos bases a la vez | W | N ⚠ | N, motor por base | N ⚠ | E | N, `using()` explícito | E | N |
| R05 Selector tipado | parcial | parcial | parcial | ✗ | ✗ | ✗ | ✗ | N |
| R06 Inspeccionar sin ejecutar | N, exige init | N, exige init | N, sólo filtros | W, exige conexión | ✗ | W | E | N |
| R07 Dos `set` y conflictos | **⚠ pierde datos** | N | N al guardar | N | ? | N | ? | N, rechaza el conflicto |
| R08 Escrituras concurrentes | N si se activa ⚠ | N si se activa ⚠ | N ⚠ | N ⚠ | ✗ ⚠ | N con `update()` | E | ? |
| R09 Índices parciales | **⚠ pierde índices** | **⚠ pierde uno, avisa** | N | N | ✗ | N, con plan | N | ✗ aún |
| R10 Fechas administradas | W ⚠ | W ⚠ | ✗ | ✗ | ✗ | N ⚠ | ✗ | N |
| R11 Referencia sin carga | N, guarda `DBRef` | N, guarda `DBRef` | ✗, siempre `$lookup` | N con `LazyReferenceField` | ✗ | ? | ? | ✗ aún |
| R12 Filtro, orden y conteo | N ⚠ | N ⚠ | N, sin proyección | N | W | N | E | N |
| R13 `find_one_and_update` | N | N | W | N | W | W | E | N |
| R14 Transacciones | N ⚠ | N ⚠ | N ⚠ | ✗ ⚠ | ✗ | N ⚠ | E | N |

R05 se detalla en §5 y R15 (licencia y compatibilidad) en §2 y §6.

## 4. Hallazgos por aspecto

### 4.1 Modelos y metadatos sin conexión (R01, R02)

En Beanie 2, `Note(title="Hola")` antes de `init_beanie()` lanza `CollectionWasNotInitialized`. Una prueba que sólo valida datos necesita base de datos o un sustituto. Beanie 3 lo corrige para modelos sin `Link`; con `Link` sigue exigiendo la inicialización.

En las dos versiones, `Note.title` como expresión no existe hasta inicializar (`AttributeError`). Nombre de colección y settings tampoco. Antes de conectar sólo queda `model_fields` de Pydantic.

ODMantic documenta `+Note` y `+Note.campo` para obtener colección y clave BSON sin conexión. Ninguna biblioteca expone campos, alias, índices y reglas en un único descriptor público.

### 4.2 Contratos (R03)

Ninguna de las bibliotecas ejecutadas deriva modelos de creación, parche o salida. En Mongoz no ejecuté este caso, y su documentación no lo menciona. Al usar el propio documento como cuerpo de un endpoint FastAPI, Beanie 2, Beanie 3 y ODMantic aceptaron un `id` elegido por el cliente, un `internal_tag` inyectado y un `created_at` falso, y respondieron 200. El campo desconocido se ignoró en vez de rechazarse.

⚠ `Field(exclude=True)` no sirve para campos internos. En Beanie 2, Beanie 3 y LightODM el campo **no se guarda en MongoDB**, sin aviso: un `password_hash` marcado así se pierde. Beanie 3 lo documenta como la forma de excluir un campo del almacenamiento. ODMantic rechaza el parámetro.

La capa propia con `create_model` heredó restricciones, rechazó extras, distinguió omitido de null y produjo OpenAPI correcto. El resultado es dinámico, así que el analizador no conoce sus campos. El prototipo de Odeem hace lo mismo con una clase declarada y, además, impide declarar un campo interno por error.

### 4.3 Contexto y varias bases (R04)

- **Beanie 2:** la clase queda ligada a la última base inicializada. Un segundo `init_beanie()` cambió el destino de todo el proceso.
- **Beanie 3:** `async with Database(...)` aísla tareas concurrentes. Cuatro comportamientos lo separan del diseño de Odeem:
  - Fuera de un bloque escribe en la base por defecto, sin error. [Su documentación lo advierte](https://github.com/BeaniePlatform/beanie/blob/main/docs/odm/multiple-databases.md).
  - La consulta queda ligada a la base donde se construye, no a la del ámbito donde se ejecuta.
  - Una base no preparada con `add_database()` da `DatabaseMismatchError`.
  - Una tarea hija puede seguir escribiendo después de cerrarse el bloque.
- **ODMantic:** un motor por base. Es simple y seguro, a cambio de pasar el motor a todas partes.
- **MongoEngine:** ⚠ `switch_db` modifica la clase. Con dos hilos, los documentos acabaron mezclados en ambas bases. Además, `Plain.objects.using("b").create(...)` guardó en la base por defecto.
- **Mongoz:** `using("base")` funcionó en concurrencia, pero hay que propagarlo en cada consulta.
- **Odeem P0:** sin bloque da `NoActiveContextError`; la consulta usa la base del ámbito donde se ejecuta; la tarea hija tardía recibe `ExpiredContextError`.

### 4.4 Consultas (R06, R12)

- Entre las alternativas, sólo MongoEngine comprueba el valor de un filtro: intenta convertirlo y falla si no puede. Odeem P0 también lo valida. `Note.meta.rating > "no soy int"` llega tal cual en Beanie y ODMantic.
- Campo anidado mal escrito: Beanie 2 genera `{"meta.ratign": 1}`; Beanie 3, ODMantic y MongoEngine lo rechazan. Mongoz acepta incluso uno inexistente de primer nivel.
- ⚠ En Beanie 2 y 3, `sort("-internal_tag")` envía el nombre Python y no el alias `itag`. MongoDB no encuentra la clave y devuelve otro orden, sin error.
- En Beanie 2 y 3, `count()` respeta el `limit` de la consulta: devolvió 2 donde había 3. Importa al paginar. Odeem P0 hacía lo mismo en el commit medido (`06b987f`); el commit `8ac3d60` del PR 1 lo cambió para devolver el total del filtro.

### 4.5 Escrituras (R07, R08, R13)

⚠ **Beanie 2.2.1 pierde cambios al encadenar `Set`.** Los operadores se combinan con `dict.update()`, así que el último `$set` sustituye al anterior:

```python
await Plain.find_one(...).update(Set({Plain.title: "t1"}), Set({Plain.body: "b1"}))
# comando enviado: {"$set": {"body": "b1"}}, sin title y sin error
```

Beanie 3 los fusiona. El conflicto entre padre e hijo (`meta` y `meta.rating`) lo rechaza el servidor en Beanie 2, Beanie 3 y MongoEngine; ninguna de las tres lo detecta antes de enviar. Odeem P0 sí rechaza los solapamientos al compilar.

Dos lectores cambian campos distintos y guardan:

| | `save()` por defecto | Alternativa | Guardar un documento ya borrado |
| --- | --- | --- | --- |
| Beanie 2 | El segundo pisa al primero | `use_state_management`, `use_revision` | Lo reinserta |
| Beanie 3 | El segundo pisa al primero y borra claves no declaradas | Igual | Lo reinserta |
| ODMantic | Conserva ambos; un submodelo se reemplaza entero | Sin revisión | ⚠ Crea un documento **incompleto** |
| MongoEngine | Conserva ambos, también en submodelos | `save_condition` manual | ⚠ Crea un documento **incompleto** |
| LightODM | El segundo pisa al primero | Ninguna | Lo reinserta |
| Mongoz | El segundo pisa al primero | `update()` con campos explícitos | Error `DocumentNotFound` |

El documento incompleto aparece porque envían sólo los campos cambiados con `upsert=True`.

En R13, 25 reclamaciones concurrentes sobre 10 documentos dieron 10 ganadores distintos en Beanie, MongoEngine, ODMantic (con la colección cruda) y la capa propia.

### 4.6 Índices (R09)

⚠ Beanie 2.2.1 identifica un índice por sus nombres de campo ordenados, sin dirección ni orden. Consecuencias observadas:

- Dos índices únicos parciales sobre `code` con filtros distintos: sólo se crea el último. La regla de unicidad del primero no existe en el servidor.
- `(a, b)`, `(b, a)` y `(a, -b)`: sólo se crea el último de los tres.

Beanie 3 resuelve el segundo caso. En el primero sigue descartando uno, aunque ahora lo avisa en el log.

ODMantic, MongoEngine y Mongoz crean los dos índices. MongoEngine crea índices en el primer uso del modelo, lo que Odeem quiere evitar (A27). Mongoz es la mejor referencia: `plan_indexes()` devuelve un plan de sólo lectura con acciones `create`, `recreate`, `retain_unmanaged` y `name_conflict`.

### 4.7 Fechas y codificación (R10)

Ninguna mantiene `updated_at` en todos los caminos. Con hooks, Beanie 2 lo actualiza en `save()` y `documento.set()`, pero no en updates por consulta. Beanie 3 ya no lo hace en `documento.set()`. En Mongoz, `auto_now=True` no cambió el valor en `save()`, `update()` ni update por consulta.

ODMantic sólo acepta fechas naive o en UTC: rechazó una con desfase `-06:00`. MongoEngine y Mongoz la devolvieron naive, ya convertida a UTC.

Un submodelo Pydantic pasado a la colección cruda falla con `InvalidDocument` en Beanie, ODMantic y LightODM. Los operadores de Beanie sí lo codifican.

### 4.8 Referencias (R11)

- **Beanie** guarda `DBRef` y no carga nada solo. Con `fetch_links=True` hace un único `aggregate`, y el campo cambia de tipo entre `Link` y el documento.
- **ODMantic** guarda sólo el id, pero cada lectura añade `$lookup`. Una referencia huérfana hace fallar la lectura completa.
- **MongoEngine** carga al acceder: leer 3 documentos y su referencia costó 1 + 3 consultas. `LazyReferenceField` lo evita.

`Ref[T]`, con sólo el id y carga explícita, no coincide con ninguna de las probadas.

### 4.9 Transacciones (R14)

El rollback funciona donde hay soporte, y ninguna de las probadas en standalone (Beanie 2 y 3, ODMantic y la capa) escribe fuera de la transacción como sustituto: todas propagan el error.

⚠ El problema es la propagación manual. En Beanie, ODMantic y Mongoz, olvidar `session=` o usar el motor equivocado dentro del bloque escribe fuera de la transacción, y ese documento sobrevivió al rollback. MongoEngine 0.29.3 no tiene API de transacciones, y `save(session=...)` acepta el argumento sin usarlo.

La capa propia, con la sesión en el `ContextVar`, no dejó documentos tras el rollback.

## 5. Tipado estático (R05)

Pyright 1.1.414 en modo `standard`, mypy 2.5.0 `--strict` y ty 1.5.0. Tabla de Pyright, el analizador primario del proyecto:

| Caso | Beanie 2 | Beanie 3 | Beanie 3 con `ref()` | ODMantic | Mongoz | LightODM | Odeem P0 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Acepta un filtro correcto | sí | **no** | sí | sí | sí | sí | sí |
| Detecta campo inexistente | sí | sí | sí | **no** | **no** | **no** | sí |
| Detecta `>` con tipo incorrecto | sí | sí | **no** | sí | **no** | **no** | sí |
| Detecta `==` con tipo incorrecto | **no** | sí, por accidente | **no** | **no** | **no** | **no** | sí |
| Detecta campo de otro modelo | **no** | sí, por accidente | **no** | **no** | **no** | **no** | sí |
| Detecta valor incorrecto en `Set` | **no** | **no** | ? | sin API | **no** | **no** | sí |
| Acepta ordenar por un campo | **no** | **no** | sí | sí, con `query.desc()` | sí, con texto | sí, con texto | sí |
| Infiere el resultado de `find_one` | sí | **no** | ? | sí | sí | sí | sí |

- "Por accidente" significa que Beanie 3 rechaza toda expresión `==`, correcta o no: el analizador ve un `bool` y `find()` ya no lo acepta.
- Beanie 3 ofrece un plugin de mypy que no probé. Pyright no admite plugins.
- En ODMantic, `Note(title="a")` sin `id` da error en los tres analizadores, aunque es válido en ejecución.
- MongoEngine no distribuye tipos y Pyright no reconoce `objects`. Un `Collection[TypedDict]` de PyMongo tipa documentos y resultados, no filtros ni updates.
- El modo `strict` de Pyright marca más líneas, muchas por tipos desconocidos de la biblioteca y no por el error buscado. Todo está en `resultados/tipado_*.json`.

**Implicación:** la forma `Note.title == "a"` no cumple S04 y S05 en Pyright, y una función como `ref()` no basta si el operador acepta `Any`. El `FieldRef[M, T]` del prototipo, con `eq(value: T)`, sí los cumple. Acertó en los 13 casos del fixture en Pyright (`standard` y `strict`), mypy y ty.

## 6. Otros aspectos

### Funciones disponibles

Según la documentación de cada proyecto; no se probaron. "—" significa que no la encontré documentada.

| | Beanie 2 | Beanie 3 | ODMantic | MongoEngine | LightODM | Mongoz | Odeem (propuesto) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Herencia | sí | sí | [no](https://github.com/art049/odmantic/issues/395) | sí | — | sí | después de R0: [design doc](../design-docs/herencia-en-una-coleccion.md) |
| Migraciones | sí | sí | — | guía manual | — | — | P6 |
| Hooks o señales | sí | sí | [no](https://github.com/art049/odmantic/issues/175) | sí | — | sí | por definir |
| Borrado lógico | sí | sí | — | — | — | — | no previsto |
| Caché de consultas | sí | sí | — | — | — | — | no previsto |
| Vistas y time series | sí | sí | — | — | — | — | no previsto |
| Cifrado de campos | — | sí | — | — | — | — | no previsto |
| Panel, MCP, auth y cola | — | sí | — | — | — | — | fuera de alcance |

Quien venga de Beanie echará en falta sobre todo herencia, migraciones y hooks.

### Licencia y gobierno

- [Beanie 3 usa BSL 1.1](https://github.com/BeaniePlatform/beanie/blob/main/LICENSE). Producción gratis sólo por debajo de 10 millones de dólares de ingresos anuales y de 250 personas. Cada versión pasa a GPL-2.0 o posterior en su fecha de cambio (2029-12-22 para esta). No se puede reutilizar su código en un proyecto Apache-2.0.
- Beanie 2 conserva Apache-2.0. No encontré un compromiso público sobre cuánto tiempo recibirá arreglos.
- ODMantic tiene abierto el issue ["Is the Project Dead?"](https://github.com/art049/odmantic/issues/513). Publicó la 1.1.0 en enero de 2026.
- LightODM tiene una estrella en GitHub y sus últimos commits son de febrero de 2026: es más un ejemplo de tamaño mínimo que una dependencia.

### Rendimiento orientativo

Leer 5000 documentos pequeños con un submodelo, servidor local, Python 3.14.6, 7 repeticiones:

| | Mediana (ms) | Rango (ms) |
| --- | --- | --- |
| PyMongo, diccionarios | 8 | 7 a 8 |
| PyMongo + `model_validate` | 24 | 18 a 48 |
| ODMantic | 37 | 35 a 60 |
| Beanie 2.2.1 (3 rondas) | 58 a 77 | 57 a 89 |
| Beanie 3.0.0b2 (3 rondas) | 94 a 132 | 89 a 161 |
| MongoEngine | 139 | 133 a 153 |

No es un benchmark: una sola máquina, un solo tipo de operación y variación alta entre rondas. Sirve para una idea: validar con Pydantic cuesta más que el driver, y la capa de Odeem debería medirse contra la segunda fila. No medí Mongoz ni LightODM.

La medición de Odeem frente a PyMongo, Pydantic y Beanie 2.4.0 está en [P3-RENDIMIENTO.md](P3-RENDIMIENTO.md).

## 7. Problemas de Beanie y respuesta de Odeem

| Problema de [REFERENCE.md §2](../REFERENCE.md) | Beanie 2.2.1 | Beanie 3.0.0b2 | Odeem propone | Diferencia real |
| --- | --- | --- | --- | --- |
| Metadatos sólo tras conectar | Confirmado | Sigue para expresiones, settings y `Link` | Descriptor offline (A02) | Sí |
| Modelo no usable sin base | Confirmado | Resuelto sin `Link` | A01 | Sólo frente a 2.x |
| Campos inexistentes o tipos incorrectos sin aviso | Confirmado en anidados y valores | Campos resueltos, valores no | Validación en la IR y selector tipado | Sí, comprobado en P0 |
| Updates descartados en silencio | Confirmado | Resuelto | Fusión o rechazo (A04) | Sólo frente a 2.x |
| Reemplazos completos accidentales | Confirmado | Más amplio: borra claves no declaradas | `replace()` explícito y diff | Sí |
| Estado global por modelo | Confirmado | Parcial: base por defecto silenciosa | Ámbito obligatorio al ejecutar (A21, A25) | Sí |
| Índices declarados que no existen | Confirmado | Parcial | Plan de sólo lectura (A10, A27) | Sí frente a Beanie, no frente a Mongoz |
| Contratos repetidos a mano | Confirmado | Sin cambios | `Contract[T]` (A11, A31) | Sí, frente a todas las ejecutadas |

## 8. Recomendaciones para el diseño

1. **Declarar los campos con `Attr[T]`.** Decidido por Uriel el 2026-12-24. El selector tipado es lo que separa a Odeem de una capa pequeña, y ese es su precio visible.
2. **Diff sin `upsert`.** Guardar un documento borrado debe fallar, como en Mongoz. Añadirlo a los criterios de P3.
3. **`Internal` independiente de `Field(exclude=True)`**, con una prueba de que el campo sí se persiste.
4. **No aceptar nombres de campo como texto** en orden ni proyección. El prototipo ya lo evita al exigir una referencia de campo.
5. **Mantener que `count()` ignore `skip` y `limit`**, por A18. El prototipo ya lo hace desde el commit `8ac3d60`, posterior a estas mediciones.
6. **Tomar como referencia el vocabulario de `plan_indexes()` de Mongoz** para el inspector de §12.
7. **Mantener `updated_at` dentro del comando compilado**, como ya hace el prototipo. Con hooks no se cubren los updates por consulta.
8. **Añadir Mongoz a RESEARCH.md §3** y actualizar allí la licencia de Beanie 3, que ya está verificada.

## 9. Límites de esta comparación

- Beanie 3 es una beta publicada el mismo día de las pruebas. Conviene repetir R0 con la versión estable.
- Probé una versión de MongoDB (9.0.9), sin sharding. Los mínimos de MongoDB siguen sin fijar.
- No se probaron streaming, cancelación, escrituras bulk, agregaciones, herencia ni migraciones.
- Los casos marcados **?** no se ejecutaron. La clasificación N, E y W es un juicio mío sobre los hechos registrados.
- Los casos salen de los requisitos de Odeem, así que lo favorecen: miden lo que Odeem quiere resolver, no la madurez ni la amplitud de cada biblioteca. El prototipo no tiene borrado, `save()`, índices reales ni referencias.
- La capa propia es una demostración, sin pruebas ni manejo de casos límite. Su tamaño real en producción sería mayor.
