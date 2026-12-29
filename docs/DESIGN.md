---
title: Odeem — Technical Design Document
id: ODEEM-DD-0001
version: 0.4.0-draft
date: 2026-12-24
status: Proposed
language: es
---

# Odeem — Technical Design Document

> One model. Many forms.

## 0. Estado y lectura

Este documento propone la implementación inicial de Odeem, una biblioteca OSS de persistencia y contratos para MongoDB y Python moderno. Complementa [REFERENCE.md](REFERENCE.md), que define propósito, principios y límites. Línea base 0.4.0-draft; los documentos pueden avanzar independientemente y no son versiones de paquetes. [RESEARCH.md](RESEARCH.md) define la investigación y gate previos a P1.

Los requisitos expresados como **DEBE** son criterios de aceptación del diseño; **DEBERÍA** señala una preferencia justificadamente revisable; **PUEDE** señala una extensión optativa. Los ejemplos de API son propuestas y no interfaces implementadas. Las decisiones de arquitectura se registrarán mediante ADRs; los resultados de prototipos deberán preceder la estabilización de firmas.

## 1. Context y problema

Los modelos de persistencia, entrada, salida y consulta representan el mismo vocabulario del dominio desde fronteras distintas. La duplicación manual de tipos, alias y restricciones crea divergencias y aumenta el coste de mantenimiento. El uso de cadenas y estado global impide que el código, los analizadores estáticos y los adaptadores compartan información suficiente.

**Tesis:** un motor de metadatos público, independiente del almacenamiento, puede ser el punto de unión entre las declaraciones Python, la validación de contratos y el compilador de operaciones MongoDB. No es necesario que el ODM controle también la capa de aplicación.

## 2. Goals y non-goals

### Goals

- G1. Mantener una fuente semántica única para campos, tipos, restricciones, aliases y referencias, con contratos de uso explícitos.
- G2. Conservar instanciación, validación e introspección independientes de la conexión.
- G3. Proporcionar consultas y escrituras compilables, con uso de tipos estáticos verificable y comprobaciones en ejecución.
- G4. Evitar mutaciones globales, escrituras inadvertidas y pérdidas de garantías silenciosas.
- G5. Derivar contratos Pydantic reales sin duplicar la definición de cada campo y sin generación obligatoria.
- G6. Ofrecer un camino controlado hacia las capacidades de PyMongo y extensiones desacopladas.
- G7. Crear una base pequeña y mantenible, con pruebas de aceptación sobre MongoDB real.

### Non-goals

Framework web, generación de endpoints, administración de usuarios, RBAC, interfaces administrativas, BI, MCP, colas integradas, motor de workflows, ORM multibase, sustitución del driver MongoDB, carga automática de objetos relacionados, garantía universal de inferencia estática y ejecución de esquemas o migraciones sin aprobación.

## 3. Scope y plataforma

| Decisión inicial | Consecuencia |
| --- | --- |
| Python >=3.14 | Estrategia greenfield: priorizar lenguaje moderno y limitar mantenimiento histórico, aceptando menor adopción inicial. No es una necesidad técnica absoluta; probar versiones antes de soportarlas. |
| Pydantic v2 | Validación de modelos y contratos; usar APIs públicas. |
| PyMongo | Transporte, pools, sesiones, transacciones y tipos BSON. API async inicialmente. |
| uv workspace | Monorepo con un lockfile compartido y distribuciones independientes; uv es herramienta de desarrollo y publicación, no dependencia del runtime. |
| Python puro para el núcleo | Distribución sencilla. Aceleradores nativos no bloquean ninguna funcionalidad. |
| Apache-2.0 (objetivo) | Licencia permisiva y contribuciones abiertas, tras revisar titularidad, nombre y dependencias. |

Los mínimos exactos de Pydantic, PyMongo y MongoDB, incluyendo soporte de transacciones y topologías, se fijarán tras una matriz de compatibilidad. No se presupone que toda versión futura funcione.

## 4. Arquitectura

```mermaid
flowchart TD
    M["Declaraciones Python / Pydantic"] --> R["Resolver de metadatos"]
    R --> D["ModelMeta / FieldMeta / ContractMeta"]
    D --> C["Derivador de contratos"]
    D --> B["Codec BSON"]
    D --> F["Expresiones y campos"]
    F --> I["IR de consulta y escritura"]
    C --> V["Modelos de entrada / salida"]
    I --> P["Compilador MongoDB"]
    B --> P
    P --> X["Ejecutor"]
    K["Ámbito activo: ContextVar + vigencia"] --> X
    X --> DB["PyMongo / MongoDB"]
    D --> S["Inspector de índices"]
    D --> A["Adaptadores opcionales"]
    V --> A
    F --> A
```

### 4.1 Organización lógica propuesta

```text
odeem/
  pyproject.toml          # workspace no publicable + herramientas comunes
  uv.lock                 # resolución del workspace, versionada
  .python-version         # versión de desarrollo acordada
  packages/
    odeem/                # único miembro inicial; distribución odeem
      pyproject.toml
      README.md
      LICENSE
      src/odeem/
        core/             # metadata, modelos, tipos, errores, resolver
        contracts/        # proyecciones y modelos de frontera
        expressions/      # referencias de campo y AST/IR
        mongo/            # codec, compiler, context, executor
        schema/           # índices e inspección de divergencias
        testing/          # utilidades de pruebas públicas
      tests/
        unit/
        typing/
        integration/
        contracts/
  examples/
  docs/
    REFERENCE.md
    DESIGN.md
    adr/
  .github/workflows/       # CI y release, cuando se implementen
  LICENSE
  README.md
  CONTRIBUTING.md
```

Este árbol representa la estructura objetivo; no es una lista de archivos ya existentes.

Empezar con una distribución modular; separar paquetes publicables únicamente cuando existan consumidores, contratos y mantenimiento que lo justifiquen. Adaptadores HTTP, migraciones y generación serán optativos y dependerán del núcleo; el núcleo nunca los importará.

| Componente | Entrada | Salida / garantía |
| --- | --- | --- |
| Resolver | Clases Python | Descriptores inmutables e inspeccionables |
| Contratos | Descriptor + selección explícita | Validador/modelo de frontera, esquema y proyección |
| Expresiones | Referencias de campo y valores | IR estructurado no ligado a conexión |
| Codec | Campo, tipo y valor | Representación BSON coherente |
| Compiler | IR + metadatos | Comando Mongo con parámetros codificados |
| OdeemContext | Base, opciones y ámbito activo | Resolución en ejecución, aislamiento por tarea y sesión |
| Inspector | Declaraciones + catálogo MongoDB | Plan de divergencias sin cambios |
| Adaptador | Contratos + IR público | Integración no dependiente de detalles privados |

### 4.2 Monorepo y workspace de uv

**Decisión:** utilizar un único repositorio con uv workspaces. La raíz no será una distribución instalable ni publicable. Cada miembro publicable tendrá su propio `pyproject.toml`, layout `src/`, dependencias declaradas, metadatos de distribución, licencia y pruebas. El workspace compartirá un único `uv.lock` versionado en Git.

```toml
# pyproject.toml de la raíz: propuesta
[project]
name = "odeem-workspace"
version = "0.0.0"
requires-python = ">=3.14"
dependencies = []

[tool.uv]
package = false

[tool.uv.workspace]
members = ["packages/*"]

[dependency-groups]
dev = [
    "pytest",
    "pytest-asyncio",
    "ruff",
    "ty",
    "pyright",
    "mypy",
]
```

Las versiones de uv, su backend y las herramientas de CI se fijarán al inicializar el repositorio. Configurar una versión de Python de desarrollo reproducible; cada miembro mantendrá su propio `requires-python` compatible con la intersección del workspace. P0 comienza con un único miembro `packages/odeem`; no crear paquetes vacíos como sustituto de límites de arquitectura.

| Distribución propuesta | Módulo de importación | Alcance | Hito |
| --- | --- | --- | --- |
| `odeem` | `odeem` | Núcleo, contratos, contexto y MongoDB | P0–P4 |
| `odeem-filters` | `odeem_filters` | Filtros externos, sin framework ([ADR-0013](adr/0013-filtros-externos.md)) | P5 |
| `odeem-adapters` | `odeem_adapters` | Un módulo y un extra por framework, como `[fastapi]` ([ADR-0014](adr/0014-adaptadores-de-frameworks.md)) | P5 |
| `odeem-migrations` | `odeem_migrations` | Migraciones de datos, seeds y su comando ([design doc](design-docs/migraciones.md)) | P6 |
| `odeem-codegen` | `odeem_codegen` | Generación estática optativa | P6, condicionado a resultados P0 |

Las extensiones dependen del núcleo, no al revés; se prohíben ciclos. Una extensión puede evolucionar y publicar versiones independientemente del núcleo, declarando los rangos de compatibilidad correspondientes. Sus nombres de distribución y disponibilidad en PyPI se comprobarán antes de publicar.

Las dependencias internas se resolverán en desarrollo usando `tool.uv.sources`. La dependencia de distribución DEBE aparecer también en `project.dependencies` con su rango de compatibilidad; los consumidores fuera de uv instalarán desde un índice estándar.

```toml
# packages/odeem-adapters/pyproject.toml
[project]
name = "odeem-adapters"
version = "0.1.0a1"
requires-python = ">=3.14"
dependencies = ["odeem>=0.1.0a1,<0.2"]

[project.optional-dependencies]
fastapi = ["fastapi>=0.118"]

[tool.uv.sources]
odeem = { workspace = true }
```

Los rangos del ejemplo son ilustrativos y deberán validarse antes de publicar el miembro. No depender de rutas locales o URLs Git como requisito de instalación pública. El paquete principal debe instalarse desde una wheel/sdist con cualquier frontend estándar compatible; el consumidor no está obligado a usar uv.

Desarrollo local y CI (una vez inicializado el workspace):

```bash
uv sync --all-packages --locked
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ty check
uv run --locked pyright
uv run --locked mypy packages/odeem/src
```

Configurar pruebas por miembro y las tres comprobaciones de P0. Pyright es primario y bloqueante para garantías estáticas; ty y mypy son compatibilidad secundaria, con resultados visibles sin prometer equivalencia. Ajustar comandos y fixtures negativos en el spike. El lockfile fija la resolución del desarrollo, no los rangos de dependencias que reciben los consumidores. Una actualización de dependencias debe revisar el diff y ejecutar la matriz de compatibilidad.

### 4.3 Construcción y distribución

Para las distribuciones Python puras, usar `uv_build` como backend PEP 517 preferido, declarado con un rango compatible en cada `[build-system]`. Confirmar la versión concreta y los requisitos de empaquetado durante P0. Si un paquete futuro requiere código nativo o construcciones no cubiertas por uv_build, podrá escoger otro backend mediante ADR; no implica cambiar el gestor del workspace ni hacer obligatorio un acelerador.

Cada miembro publicable debe generar una wheel y una sdist estándar. Por ejemplo, desde la raíz del repositorio:

```bash
uv build --package odeem --no-sources --out-dir dist/odeem
```

`--no-sources` verifica que el build no dependa de fuentes locales configuradas exclusivamente para uv. No sustituye la verificación de las dependencias runtime. Comprobar el contenido de wheel y sdist, los metadatos (nombre, versión, licencia, requires-python, dependencias) y que incluya la marca `py.typed` si se anuncia soporte de tipado conforme a PEP 561. En cada miembro, declarar y empaquetar README y licencia con rutas válidas dentro de su propia sdist; no depender de archivos externos al directorio publicable.

**Aislamiento obligatorio:** un workspace comparte entorno y puede ocultar imports de dependencias de otros miembros. Para liberar un miembro, instalar su wheel en un entorno limpio sin fuentes editables ni dependencias de desarrollo; repetir con sdist o wheel reconstruida a partir de ella. Ejecutar smoke tests de importación, versión, API y comportamiento básico. Si una dependencia interna aún no está disponible en el índice elegido, instalar explícitamente las wheels candidatas en orden de dependencias para probar el conjunto; no publicar una extensión antes de que su rango de núcleo sea resoluble. El núcleo no debe necesitar FastAPI, extensiones, generación ni uv al ejecutarse.

### 4.4 Versionado y pipeline de releases

- Versiones por distribución mediante `project.version` conforme a PEP 440; releases experimentales identificadas como pre-releases, por ejemplo `0.1.0a1`. Los documentos tienen un versionado independiente de los paquetes.
- Tags por miembro (propuesta: `odeem-v0.1.0a1`). Comprobar que tag, versión y miembro coincidan. No publicar por cada push a main.
- CI de pull requests: sincronización bloqueada, lint, typing, pruebas unitarias e integración MongoDB, verificación de dependencias y build de miembros afectados (incluidos dependientes).
- Release: generar artefactos una sola vez desde el commit etiquetado, guardar wheels/sdists y comprobarlos en entornos aislados; si todos los gates pasan, publicar únicamente los artefactos verificados del miembro autorizado.
- Publicar primero el núcleo; publicar extensiones después de sus dependencias. Validar inicialmente el flujo en TestPyPI en la medida de lo posible, resolviendo dependencias desde índices confiables; verificar la instalación final desde PyPI.
- Preferir Trusted Publishing mediante OIDC de GitHub Actions a tokens persistentes; configurar el publicador de PyPI y un entorno GitHub de release con aprobación cuando sea viable. Conceder `id-token: write` sólo al job de publicación y mínimos permisos al resto. El job no publica código de PRs no confiables. No guardar credenciales en el repositorio.
- Publicación posterior a aprobación explícita; no activar workflow de release durante la revisión del diseño. Comando ilustrativo en el job autorizado: `uv publish dist/odeem/*.whl dist/odeem/*.tar.gz`. Los artefactos deben proceder de un directorio limpio de ese miembro y de esa versión.
- Publicar changelog y enlace al tag/commit. No sobrescribir versiones publicadas: corregir con versión nueva y, si es necesario, retirar una versión mediante los mecanismos del índice.

Esta sección define la estrategia, no confirma disponibilidad del nombre ni configuración de PyPI, workflows o dependencias. La publicación inicial requiere revisión de los documentos, cumplimiento de los gates y autorización del mantenedor.

## 5. Modelo semántico y metadatos

### 5.1 Declaración

Los modelos son clases Pydantic normales o subclases delgadas de ellas. Construir un modelo completo con los datos exigidos por su contrato no requiere registrar una colección ni conectarse. Los contratos de creación excluyen metadatos administrados por persistencia; la instancia persistida define sus propios requisitos.

```python
from datetime import datetime
from typing import Annotated
from odeem import Attr, Model, Id, Generated, Internal, CreatedAt, default

class Note(Model):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[str]
    body: Attr[str]
    internal_tag: Attr[Annotated[str, Internal()]] = default("default")  # ilustrativo
    created_at: Attr[Annotated[datetime, CreatedAt()]]
```

Los marcadores son ejemplos conceptuales; distinguir tipos, restricciones de negocio, generación de valores y opciones de persistencia. `Internal` excluye de contratos externos; no equivale a cifrado ni a permisos.

La configuración de colección será un valor inmutable y tipado, no una clase Settings anidada. Identidad BSON, generación de identificador y aliases se declaran explícitamente. No asumir que todos los identificadores son ObjectId.

### 5.2 Descriptor

El descriptor DEBE exponer, como mínimo:

- Identidad del modelo y nombre lógico de colección.
- Campos por nombre Python y nombre BSON, distinguiendo alias HTTP si se declara.
- Tipo anotado, nulabilidad, requisito de presencia, valor/fábrica por defecto, restricciones y metadata extensible.
- Rutas de subdocumentos y elementos de secuencias.
- Identidad y relaciones, índices y reglas administradas de escritura.
- Clasificación interna de campos y contratos conocidos.

Un descriptor de referencia conceptual:

```python
@dataclass(frozen=True, slots=True)
class FieldMeta:
    name: str
    bson_name: str
    annotation: object
    required: bool
    nullable: bool
    markers: tuple[object, ...]
```

El ejemplo no agota los atributos ni presupone que el objeto annotation sea serializable. Los descriptores internos de Python podrán contener tipos y funciones; cuando se exporten a JSON se usará una representación explícita, versionada, sin valores secretos ni serialización arbitraria de código.

El resolver usa introspección pública de Pydantic y las capacidades de anotaciones de Python 3.14. Las referencias adelantadas se resuelven cuando se completan los descriptores; una API explícita de resolución o rebuild permite diagnosticar tipos aún no disponibles sin conectar MongoDB. No se exige un registro de modelos por base. No se evalúan anotaciones de entradas de usuarios no confiables. La detección de colisiones de alias y relaciones ambiguas es obligatoria.

### 5.3 Resolución de metadatos y ausencia de registro obligatorio

Puede existir una caché de descriptores por identidad de clase que no almacene credenciales, bases ni conexiones. La resolución de metadatos ocurre al completar o inspeccionar una declaración y no realiza IO. Ningún modelo se vincula a un contexto por mutación de la clase.

Los modelos no requieren una lista previa para acceder a una colección. El ejecutor resuelve el descriptor del modelo de la consulta y el destino usando el contexto activo. Referencias adelantadas no resueltas producen un error accionable antes de operar; la resolución explícita no se confunde con inicializar la persistencia.

Se PUEDE proporcionar una utilidad opcional de inventario de modelos para inspección, detección de conflictos y planes de índices de varias colecciones. No es un prerrequisito de CRUD ni un registro global. Las colecciones no catalogadas previamente se resuelven con su nombre declarado y la configuración del contexto; las colisiones incompatibles que se detecten deben diagnosticarse. No se promete detectar todas las colisiones posibles entre modelos aún no utilizados.

## 6. Contratos y proyecciones

### 6.1 Semántica

Un contrato define una frontera mediante selección positiva. La API estática candidata es una clase declarada, verificada contra el modelo de origen al construir/completar el esquema. Repite campos y tipos necesarios para los analizadores, pero reutiliza restricciones, aliases y validadores compatibles del descriptor.

```python
class NoteCreate(Contract[Note]):
    title: str
    body: str

class NoteSummary(Contract[Note]):
    id: Id
    title: str
    created_at: datetime

# Forma dinámica: validación runtime.
NotePatch = Note.contract(include=("title", "body"), partial=True)
```

`Contract[T]` es una propuesta a verificar en P0; la clase debe rechazar campos no existentes, tipos incompatibles o exposición de campos internos. Una extensión no persistente requiere declaración explícita. No asumir que comparar anotaciones por identidad de objeto demuestra compatibilidad. Un resultado de `Note.contract(...)` puede ser un modelo Pydantic válido en runtime, pero no garantiza una anotación estática válida ni autocompletado; no usarlo como forma principal de endpoints tipados. P0 debe resolver asimismo los contratos parciales declarados.

Los nombres de clase y su identidad deben ser estables; si dos contratos tienen el mismo nombre en un mismo ámbito de identificación de esquemas y formas distintas, reportar conflicto. En primera versión, las selecciones dinámicas podrán usar nombres validados; el selector tipado dependerá del spike.

- Los contratos de entrada rechazan campos extras y no permiten alterar identidad o campos gestionados salvo una capacidad explícita.
- Un contrato parcial no convierte todos los campos en nullable. Distingue omitido, valor explícito y null permitido; excluir únicamente los campos no provistos al compilar escrituras.
- La salida selecciona campos explícitos y no habilita nuevos automáticamente cuando el modelo se amplía.
- Los campos internos no aparecen en contratos externos ni en selecciones anidadas o serializaciones externas derivadas. Una proyección interna privilegiada, si se introduce, tendrá API separada.
- Clasificación externa o interna y diferencia consulta/respuesta se representan en el descriptor. Una proyección sobre MongoDB no reemplaza la validación de salida.
- Un contrato puede añadir campos que no son persistentes para un caso de uso; la transformación y autorización pertenecen a la aplicación.
- No copiar validadores de modelo que dependan de campos excluidos. Si una invariante no puede validarse con la selección disponible, exigir una regla explícita o validación de la entidad completa en el lugar adecuado.
- Los validadores personalizados con dependencias o efectos no se traducen automáticamente a BSON, JSON Schema ni operaciones de servidor.

El derivador construirá modelos Pydantic reales en runtime mediante APIs públicas, con estrategias explícitas para validación, serialización, defaults y restricciones, y probará cada categoría. La generación estática de código será siempre un complemento, no un prerrequisito.

### 6.2 Integración HTTP posterior

Una integración puede ofrecer modelos derivados utilizables en un endpoint FastAPI sin que el núcleo tenga dependencia de FastAPI. Un middleware o dependencia opcional activará un ámbito por solicitud usando el contexto autorizado por la aplicación, y lo mantendrá vigente hasta terminar la respuesta o streaming, incluida la limpieza. No se generan rutas automáticamente, y no se concede acceso solo porque exista un contrato. La capa de aplicación aplica autenticación, autorización y acciones. Los trabajos en background activan su propio ámbito.

```python
@router.get("/{note_id}", response_model=NoteSummary)
async def get_note(note_id: str):
    note = await notes.get(note_id)
    return note
```

Ejemplo orientativo: el adaptador debe demostrar que OpenAPI, validación, proyección y serialización tienen semántica coherente. Usar contratos declarados en anotaciones estáticas. El lifespan administra recursos, no activa por sí solo el contexto de los endpoints. Validar activación por petición, streaming y cleanup.

Filtros implementados en P5, en el paquete `odeem-filters`: [ADR-0013](adr/0013-filtros-externos.md), aceptado. Los adaptadores
están en `odeem-adapters`: [ADR-0014](adr/0014-adaptadores-de-frameworks.md), aceptado. La documentación
para usuarios son los docstrings y la [guía](guide/README.md), en inglés, cuyos ejemplos ejecuta la suite. No hay
generador ni sitio web en este repositorio: la página pública irá en otro.

### 6.3 Ciclo de vida de una entidad

La entidad persistida tiene identidad y fechas requeridas. No introducir un sentinel incompatible ni una falsa nulabilidad. Un contrato de creación excluye valores administrados; la inserción acepta un contrato apto o una entidad completa validada y devuelve la entidad completa validada. Una fábrica explícita puede generar id en cliente; si se materializa durante persistencia, el contrato de entrada no lo exige. Los timestamps tienen semántica declarada de inserción/creación y modificación (UTC).

```python
async with db:
    note = await Note.insert(NoteCreate(title="Hello", body="Text"))
```

El ejemplo declara un default ilustrativo para internal_tag y presupone que los otros campos obligatorios son gestionados. Cualquier valor de negocio obligatorio sin default debe aportarse mediante contrato interno o acción. Validar la entidad completa antes de escribir cuando los valores estén disponibles y validar el resultado materializado del servidor. No prometer atomicidad de escritura más lectura posterior si no existe. P0 debe comprobar la forma de creación; P2, su persistencia real.

## 7. Spike P0: tipado estático y DX

El problema central no es construir una clase en runtime, sino lograr que los analizadores estáticos comprendan campos y proyecciones dinámicamente derivados sin un plugin exclusivo ni generación obligatoria.

Comparar:

| Opción | Ventaja | Riesgo |
| --- | --- | --- |
| Descriptor de acceso dual en clase/instancia | `Note.title` como campo, instancia como str | Interacción con Pydantic y sus analizadores |
| Espacio de nombres `Note.fields.title` | Separa atributo persistido de expresión | Inferencia de atributos dinámicos |
| Función `fields(Note)` | API explícita, desacoplada | Requiere solución estática para devolver nombres concretos |
| Proyección con clase declarada | Resultado estáticamente conocido | Requiere declaración adicional |
| Proyección dinámica | Reutilización natural en runtime | Tipo estático puede ser genérico o incompleto |
| Stubs o código generado optativo | Tipos exactos inspeccionables | Sincronización y mantenimiento |

Usar Python moderno: genéricos con sintaxis nativa, `Protocol`, `Annotated`, `Self` y mecanismos de anotación diferida cuando aporten valor. No recurrir a APIs privadas de Pydantic si existe una alternativa estable. El prototipo comparará métodos de comparación explícita y operadores; `__eq__` por sí mismo no garantiza incompatibilidades de tipos detectables.

### Matriz de casos de tipado

- Campos existentes e inexistentes.
- Valores compatibles e incompatibles (int/str, tipos nullable y enum).
- Atributos de instancia frente a referencias de clase.
- Rutas anidadas, listas, alias y referencias.
- Tipado de `find`, `find_one`, `set`, `select`, paginación y ausencia de resultado.
- Contrato dinámico, contrato estático y proyección estructural.
- Uso de campos entre modelos incorrectos.

Ejecutar snippets positivos y negativos con Pyright (principal), mypy y ty (compatibilidad secundaria); registrar versión, configuración, errores esperados, errores detectados y límites. Diferencias secundarias no bloquean si Pyright y runtime cumplen el contrato; documentar explícitamente el soporte real. No usar supresiones para simular soporte estático. Cada caso positivo deberá pasar en el conjunto de verificadores soportados; los negativos de la API declarada como type-safe deberán fallar donde se promete ese soporte. Donde el lenguaje no permita inferencia fiable, usar validación runtime y documentarlo.

### Decisión de salida P0

**Resuelto:** los campos se declaran con `Attr[T]` y `Note.title` es la referencia tipada; véase [ADR-0002](adr/0002-selector-de-campos.md). Lo que sigue es el criterio con el que se evaluó.

Probar un descriptor declarado e integrado con Pydantic; contrastarlo con namespace tipado, `fields(Note)` y otros mecanismos que no dupliquen innecesariamente definiciones. Si no se obtienen proyecciones inferidas, utilizar contratos declarados estáticos y contratos dinámicos runtime. Codegen y stubs son optativos. No depender de una PEP futura.

**Go/No-Go:** ejecutar [RESEARCH.md](RESEARCH.md) antes de P1: comparación reproducible con bibliotecas existentes, selector con casos básicos estáticamente comprobables en Pyright, contratos declarados verificables con Pydantic/FastAPI y flujo de creación válido. No exigir generación, plugin exclusivo, APIs privadas/inestables ni duplicar manualmente todos los campos en otra definición. Si falla una de estas condiciones, no iniciar el núcleo: cambiar diseño y repetir el spike, o abandonar el ODM independiente si una extensión existente satisface los casos con menor complejidad y mantenimiento. Documentar resultados no equivale a pasar P0.

## 8. Expresiones y representación intermedia (IR)

Una expresión representa rutas y operaciones, no diccionarios de MongoDB ni booleanos Python. Los nombres se resuelven contra el descriptor:

```python
query = Note.find().where(Note.title.eq("Hello"))
query = query.sort(Note.created_at.desc()).limit(20)
command = query.compile()
```

El compilador interpreta una IR de nodos inmutables y estructurados:

```text
Find(model=Note,
     predicate=Equal(FieldPath("title"), Literal("Hello")),
     sort=[Descending(FieldPath("created_at"))],
     limit=20)
```

### Reglas

- Caminos válidos para el modelo y operación; alias Python se resuelve a nombre BSON una sola vez. Las restricciones propias del contexto activo se validan al ejecutar.
- Valores validados y codificados conforme al tipo del campo antes de llegar al driver.
- Operadores con compatibilidad de tipos y semántica documentadas.
- Nodos explícitos para comparaciones, composición lógica, orden, proyección y operadores de escritura.
- Consultas reutilizables sin modificar su IR original. Una expresión no se evalúa accidentalmente con `bool()`; combinar mediante operadores o métodos explícitamente soportados.
- Compilación determinista de la IR, sin servidor, ámbito activo ni operaciones de negocio. Defaults o timestamps dependientes del tiempo reciben un parámetro de compilación explícito o usan operadores de servidor; se documentan.
- La IR no captura un contexto ni una sesión. Describe modelo, colección lógica y operación; el destino físico, las opciones del contexto y la sesión se resuelven al comenzar la ejecución. Si se necesita inspeccionar un comando con opciones o colección física concretas, estas se suministran explícitamente a la compilación sin activar una conexión. El comando final ejecutado puede diferir del plan lógico por esas opciones documentadas.
- Una API pública de inspección expone BSON preparado o una representación de comando con secretos redactados. Inspeccionar un comando no lo ejecuta.
- `explain()` solicita el plan real al servidor y se distingue de `compile()`.
- Proporcionar una entrada cruda deliberada y documentada para operadores que el constructor no soporte; la entrada externa nunca se interpreta como ese modo.

El núcleo soportará inicialmente igualdad, comparación, pertenencia, lógica, orden, proyección y paginación simple. Extender operadores con pruebas. No pretender tipar todo el lenguaje de agregación de MongoDB en v0.1; ofrecer pipelines explícitos y un modelo de resultado en etapas posteriores.

## 9. Contexto de ejecución, lectura y referencias

### 9.1 Decisión: contexto ligado a la ejecución

**El contexto pertenece a la ejecución, no al modelo.** No existe inicialización o vinculación obligatoria por modelos; la biblioteca administra internamente el contexto activo de una tarea. La activación es explícita y la resolución del destino es estado ambiental delimitado por tarea. Para scripts y pruebas: `await query.to_list(using=db)` activa un ámbito gestionado si no existe uno; si existe, valida compatibilidad y no permite saltarse una transacción ni revivir un ámbito expirado. No hay conexión global de modelo. Un cursor/stream prolongado requiere un ámbito gestionado sostenido por el consumidor.

```python
a = OdeemContext(client["db_a"])
b = OdeemContext(client["db_b"])

query = Note.find().where(Note.title.eq("A"))

async with a:
    left = await query.one_or_none()
    async with b:
        right = await query.one_or_none()
    # a vuelve a estar activo.
    again = await query.one_or_none()
```

El bloque `async with` activa el contexto, no crea índices, no ejecuta migraciones y no cierra automáticamente un cliente suministrado por el usuario. Si Odeem crea un cliente, la apertura y el cierre de ese recurso tendrán un ciclo de vida explícito, distinto de activar un ámbito.

Un mismo objeto `OdeemContext` DEBE poder activarse en tareas independientes o ámbitos anidados, incluso simultáneamente. El token de activación no se guarda como atributo compartido de la configuración del contexto. La clase del modelo y la consulta no reciben estado de base.

### 9.2 Resolución y vigencia

Utilizar `contextvars.ContextVar` de la biblioteca estándar de Python. Su valor es un descriptor del ámbito activo (frame) con contexto, identidad de activación, estado de vigencia y, cuando corresponda, información de sesión. La configuración del contexto es separada del frame creado por cada activación.

Esquema interno conceptual (no implementación final):

```python
_active_scope: ContextVar[Scope | None] = ContextVar(
    "odeem.active_scope", default=None
)

def require_scope() -> Scope:
    scope = _active_scope.get()
    if scope is None:
        raise NoActiveContextError()
    if not scope.is_active:
        raise ExpiredContextError()
    return scope
```

Al activar un contexto se crea un frame nuevo y se conserva su token en una estructura propia de esa activación y tarea. Al salir, se invalida el frame, se aplica la política de operaciones pendientes y se restaura el valor anterior en un bloque finally, incluso ante excepción o cancelación. Python 3.14 permite usar tokens de ContextVar como gestores de contexto; la implementación puede utilizar ese mecanismo cuando se adapte al ciclo asíncrono.

| Operación | Ámbito activo |
| --- | --- |
| Construir/validar modelo, metadata, derivar contratos | No |
| Construir consulta/IR, compilar plan | No |
| Resolver colección física y ejecutar consulta, insertar, actualizar, eliminar | Sí |
| Abrir/consumir cursor, explain real, conteo | Sí |
| Inspeccionar/aplicar índices reales | Sí |
| Activar transacción | Sí |

Resolver y verificar el contexto **al ejecutar**, no al construir. En ausencia de un ámbito válido devolver un error específico antes de acceder al driver. Nunca elegir una base por defecto silenciosa. Una IR construida en un ámbito y ejecutada en otro usa el ámbito de ejecución, intencionalmente; no obstante, un cursor o resultado de streaming ya iniciado queda ligado al frame de origen y no puede reanudarse desde otro ámbito.

Ejemplo de fallo:

```python
query = Note.find().where(Note.title.eq("A"))
command = query.compile()  # válido fuera de un ámbito
await query.to_list()     # NoActiveContextError, sin acceso al driver
```

### 9.3 Concurrencia, recursos y tareas hijas

- ContextVar aísla el valor activo entre tareas; las tareas asyncio recién creadas pueden heredar una copia del contexto actual, que contiene referencias a los mismos objetos. Esa herencia no amplía la vida útil del ámbito.
- La invalidación del frame debe ser observable por tareas hijas que lo heredaron. Una tarea diferida que intente operar tras finalizar el bloque debe recibir `ExpiredContextError` aunque conserve una referencia al frame.
- Usar concurrencia estructurada dentro del bloque. La salida impide que comiencen nuevas operaciones, y coordina el drenaje o cancelación/diagnóstico de operaciones en curso y cursores abiertos antes de liberar recursos propios. Un comando ya aceptado por MongoDB no se puede deshacer por invalidar el ámbito: su resultado se trata según la semántica de la operación y del driver.
- Los frames de tareas independientes no se invalidan entre sí. Salir de un bloque anidado restaura el anterior sin alterar sus recursos.
- Los trabajos en background activan su propio contexto. Cruzar procesos/hilos no hereda implícitamente recursos ni autorización. Probar gather, TaskGroup, cancelación, generadores abandonados y cierre anticipado: no dejar un frame activo en el llamador desde un generador suspendido ni restaurar un token en otra tarea. Lifespan administra recursos, no ámbito de petición; el error sin contexto debe sugerir activación por solicitud o using=db.
- Una sesión transaccional activa queda ligada al ámbito y a su tarea propietaria. Rechazar acceso concurrente desde otras tareas o cambio a otro contexto mientras la transacción esté activa. No compartir una sesión de forma accidental.
- El contexto no es una autorización; la aplicación elige qué base, usuario o tenant puede activar.

El ejecutor usa PyMongo asíncrono. Las garantías de vigencia se comprueban también al abrir/consumir cursores y ejecutar comandos derivados; el modo driver crudo se distingue de la API gestionada.

### 9.4 Cardinalidades y lectura

Cardinalidades de lectura se declaran (`one_or_none`, `one`, `to_list`); distinguir no encontrado de múltiples resultados cuando corresponda. Una proyección no debe materializar una entidad completa inválida.

### Referencias

```python
class Membership(Model):
    id: Attr[Annotated[Id, Generated()]]
    user: Attr[Ref[User]]
    role: Attr[str]
```

Implementado en P4: [ADR-0011](adr/0011-referencias-explicitas.md), aceptado.

`Ref[T]` almacena exclusivamente el identificador compatible del modelo referenciado (p. ej., ObjectId o string); no un DBRef por defecto. La carga es explícita, por consulta agrupada con `$in` o mediante `$lookup` compatible con la topología y el contexto. Las referencias no se transforman en objetos de un tipo diferente según opciones de consulta. Una vista expandida declara un contrato de resultado distinto.

No se ofrecen claves foráneas ni cascadas automáticas. Una herramienta de diagnóstico podrá detectar referencias huérfanas; no garantiza ausencia de carreras. El tipado de identificadores por entidad será evaluado en P0 con un posible `Id[T]`; la primera versión puede utilizar un tipo de identidad ligero y validación de contexto si el enfoque avanzado no es fiable.

## 10. Escrituras, concurrencia y transacciones

### 10.1 Compilación de actualizaciones

```python
async with db:
    await (
        Note.update()
        .where(Note.id.eq(note_id))
        .set(Note.title, "New title")
        .set(Note.body, "New text")
        .one()
    )
```

Los operadores compatibles se fusionan sin perder campos. Se rechazan combinaciones contradictorias sobre la misma ruta o rutas padre/hijo superpuestas, salvo semántica concreta expresamente documentada. Una operación de alcance único no promete unicidad del filtro: el contrato debe definir la cardinalidad y el comportamiento cuando no hay coincidencias. Las operaciones masivas serán explícitas.

Priorizar `$set`, `$unset`, `$inc`, `$addToSet`, `$pull` y variantes verificadas. P2 incluye find_one_and_update: un único comando atómico de servidor, con filtro, update, orden/proyección cuando corresponda, retorno anterior o posterior explícito y ausencia de coincidencia definida. No emular con find + update; probar reclamación condicional concurrente. El compilador preserva codificación, sesión y aliases. Pipelines y array filters se incorporan sólo con validación y pruebas específicas.

### 10.2 Persistencia por instancia

El comportamiento por defecto, si se ofrece `save()`, DEBE enviar únicamente campos modificados respecto de una instantánea válida de lectura. El borrado de un campo y la asignación a null son operaciones distintas. Mutaciones anidadas y arrays se someten a una estrategia documentada; reemplazar un array completo puede generar conflictos aunque los campos exteriores sean disjuntos.

Una creación debe usar inserción explícita con un contrato apto o entidad completa (sección 6.3); una instancia sin fotografía válida no se guarda mediante diff silencioso. El reemplazo completo exige `replace()` o una operación equivalente. El alcance inicial puede liberar primero actualizaciones explícitas, dejando el seguimiento profundo de instancias para un hito posterior.

Cambios disjuntos a escala de ruta BSON no se pisan si el operador no reemplaza su ancestro. Para la escritura sobre la misma ruta, Odeem no promete detección por defecto: una revisión optimista configurable compara la revisión esperada y la incrementa atómicamente. Un fallo por versión devuelve un conflicto explícito; no reintentar automáticamente transformaciones de negocio. Revisión y updates por filtro siguen un contrato coherente.

Implementado en P3: [ADR-0010](adr/0010-guardado-por-instancia-y-revision.md).

### 10.3 Valores administrados y eventos

Campos como `created_at` y `updated_at` se materializan o actualizan en caminos compilados que correspondan a su semántica. Documentar inserción, upsert, update, replace y escritura bulk; los caminos no compatibles deben rechazarse o anunciar limitaciones antes de ejecutar. Usar una política consistente de UTC y precisión BSON.

Escritura en bloque: [design doc](design-docs/escrituras-en-bloque.md), aceptado.

Los hooks arbitrarios no se equiparan a reglas declarativas. Un hook registra qué operaciones cubre y si se ejecuta por documento o comando. No asumir que un hook aplicado a una instancia puede ejecutarse para cada documento de un bulk. El modo raw explicita que no conserva automáticamente hooks, fechas, revisiones o validación del documento completo.

### 10.4 Sesión

```python
async with db:
    async with transaction():
        note = await Note.insert(NoteCreate(title="Draft", body="Text"))
        await Note.update().where(Note.id.eq(note.id)).set(Note.title, "Revised").one()
```

La API propuesta usa un ámbito transaccional ligado a la sesión del contexto activo. `transaction()` exige un ámbito vigente; el ejecutor obtiene la sesión sin inspección de firmas ni inyección de kwargs. Prohibir reutilizar sesiones de otro contexto, ejecutar operaciones paralelas con la misma sesión y anidar transacciones sin una política soportada (inicialmente, rechazar nuevos ámbitos y transacciones anidadas durante una transacción). Salida normal confirma; excepción o cancelación aborta cuando corresponde, libera la sesión y restaura el contexto; los resultados indeterminados de commit son errores explícitos. Si el servidor no admite la transacción, se devuelve un error claro; jamás se ejecutan escrituras no transaccionales como sustitución. No reintentar operaciones arbitrarias con efectos externos.

## 11. Codificación BSON y escape hatch

Un codec público codifica valores mediante metadata del campo y reglas documentadas: ObjectId, fechas UTC, submodelos, listas, enums, alias y tipos adicionales declarados. JSON y BSON son representaciones diferentes; una serialización JSON no equivale a una codificación BSON.

Se ofrecerá una forma deliberada de ejecutar comandos con PyMongo y, cuando sea viable, reutilizar la codificación y sesión del contexto. Se distinguirán dos niveles:

1. **Comando compilado o extensión validada:** conserva las garantías documentadas del compilador.
2. **Driver crudo:** ofrece acceso total; el usuario asume invariantes no aplicadas. No se promete que las escrituras crudas mantengan fechas, revisiones, restricciones de modelo o contratos.

El modo crudo no estará accesible directamente desde filtros HTTP ni aceptará documentos de usuario sin política de validación.

## 12. Índices y evolución de esquema

Cada índice tiene nombre, claves ordenadas y opciones relevantes (unique, partialFilterExpression, sparse, TTL, collation, etc. según soporte). Detectar identidades y conflictos tanto por nombre como por claves/opciones; no eliminar declaraciones distintas por compartir claves. MongoDB puede limitar combinaciones; el inspector las reporta en lugar de inventar compatibilidad.

Implementado en P4: [ADR-0006](adr/0006-indices-declarados-e-inspeccion.md), aceptado. La API es `Note.inspect_indexes()`.

El inspector produce un plan de sólo lectura: ausentes, equivalentes, diferentes, adicionales, conflictos y opciones no comparables. Distinguir índices gestionados de índices externos. No crear, ocultar o eliminar índices automáticamente al importar, activar un contexto o ejecutar la primera consulta. Inspección real y eventual aplicación requieren un ámbito activo.

```python
async with db:
    plan = await Note.inspect_indexes()
    # Primera versión: sólo inspección; un aplicador posterior será explícito.
```

Más adelante, un aplicador explícito podrá aceptar el plan revisado, con confirmación para operaciones destructivas y gestión de errores por restricciones existentes. Migración de datos y esquema se diseñará fuera del núcleo: historial por migración, dependencias, bloqueo, dry-run y recuperación. Inferir un renombre o significado de una transformación no es fiable. Los planes generados se revisan antes de ejecutar.

Los validadores MongoDB derivados representan únicamente restricciones traducibles. Validadores arbitrarios de Python y validadores dependientes de servicios externos quedan fuera de ese contrato. Declarar el subconjunto soportado y diagnosticar cualquier pérdida de semántica.

## 13. Seguridad, privacidad y límites

| Riesgo | Control requerido |
| --- | --- |
| Mass assignment | Selección positiva, rechazo de campos adicionales, bloqueo de identidad y campos administrados |
| Exposición de datos internos | Contratos externos específicos, validación de salida y resolución recursiva de campos internos |
| Inyección de operadores | AST y codec estructurados; no ejecutar operadores proporcionados por el usuario como documentos crudos |
| Filtros costosos | El adaptador externo limita operadores, rutas, profundidad, tamaño y paginación; el contexto puede definir timeouts |
| Deriva entre count y list | Compilar el mismo predicado para filtrado, conteo y paginación |
| Datos sensibles en logs | Redacción por metadatos y mensajes con ruta/código de error, no valores secretos ni cadenas de conexión |
| Pérdida de actualización | Merge seguro, diff parcial, replace explícito y revisión optativa |
| Aislamiento de contextos | Ámbito por activación y tarea; ContextVar; vigencia verificada; ausencia de estado de base en clases; sesión explícita |
| Índices o esquemas destructivos | Inspección sin efectos, ejecución revisada y explícita |
| Escapes / extensiones | Capacidad raw deliberada, documentación de garantías perdidas |

Un contrato de datos no autentica actores ni concede permisos. Las reglas de acceso, scope por tenant, límites de seguridad del producto y autorización por objeto pertenecen a la aplicación o al adaptador que las declare. Odeem no debe presentar `Internal` como cifrado a nivel de campo.

## 14. Testing y observabilidad

### Capas

- **Unit:** metadata, modelos sin conexión, URI/alias, contratos, AST, codec, merge de operadores, snapshots del comando y errores.
- **Typing:** fixtures de código correcto e incorrecto, ejecutadas en CI con analizadores versionados y expectativas verificadas.
- **Integración:** MongoDB real en entorno efímero, base independiente por prueba, topología adecuada para sesiones/transacciones; comparar comandos e invariantes de datos.
- **Contratos:** comparar formas de entrada y salida, validación Pydantic y esquema publicado; pruebas de omisión vs null y exclusión de secretos en campos anidados.
- **Compatibilidad:** matriz soportada de Python, Pydantic, PyMongo, MongoDB y sistemas operativos pertinentes.
- **Rendimiento:** medir construcción de metadata, compilación, codec, lecturas y escrituras bulk frente a PyMongo directo. Registrar distribución de latencia, tamaño de datos, hardware y configuración.

No implementar un motor de evaluación en memoria que se haga pasar por MongoDB; probar expresiones por compilación e integración por servidor real. Se admiten dobles del transporte para errores específicos, sin equipararlos a semántica MongoDB.

Diagnósticos: tipo de excepción y código estable, operación, modelo y ruta; propuesta de corrección cuando sea posible. Logging estándar y métricas optativas, nunca un servicio obligatorio. Ejemplos de categorías propuestas: `UnknownFieldError`, `InvalidContractError`, `ConflictingUpdateError`, `RevisionConflictError`, `IndexConflictError`, `UnsupportedTransactionError`. Los nombres definitivos se fijarán al implementar.

## 15. Criterios de aceptación

| ID | Caso | Resultado verificable | Hito |
| --- | --- | --- | --- |
| A01 | Construcción offline | Un modelo completo se valida sin IO; una entrada inválida falla | P1 |
| A02 | Metadata y alias | Nombre Python, BSON y tipos se consultan antes de conectar; colisiones fallan | P1 |
| A03 | Dos contextos | Una clase opera en dos bases simultáneamente sin vincularla ni registrarla previamente; el ámbito anidado restaura al anterior | P2 |
| A04 | Dos asignaciones | Dos set sobre campos distintos se conservan; conflicto o solapamiento se rechazan | P2 |
| A05 | Concurrencia disjunta | Dos instancias con cambios en rutas diferentes no se pisan bajo diff parcial | P3 |
| A06 | Revisión | Segunda escritura con revisión obsoleta falla en modo optimista | P3 |
| A07 | Tipado | Matriz P0 documenta resultados y la API prometida pasa los casos positivos/negativos | P0 |
| A08 | Codec | Submodelo, ObjectId, fechas y alias generan el mismo BSON en los caminos compatibles | P2 |
| A09 | Fechas | Campos administrados son correctos en las operaciones compiladas soportadas | P2 |
| A10 | Índices parciales | Dos declaraciones con mismas claves y filtros distintos no desaparecen: se informan ambas o conflicto | P4 |
| A11 | Contratos | Campos internos/extra se excluyen/rechazan; cambios del modelo no amplían una salida | P1 |
| A12 | Patch | Omitido y null explícito generan resultados distintos; null inválido falla | P1 |
| A13 | Inspección | Compilar sin DB devuelve comando reproducible; no ejecuta | P2 |
| A14 | Transacción | Una transacción no soportada falla antes de una escritura alternativa | P2 |
| A15 | Referencias | Se persiste sólo id; lectura ordinaria no dispara consultas relacionadas | P4 |
| A16 | Filtros | Fechas, ids y texto numérico se convierten según metadata; no según heurísticas globales | P5 |
| A17 | Política externa | Filtro, orden, proyección e includes pasan por la política de la aplicación | P5 |
| A18 | Conteo y lista | Predicados comparten compilación y resultados coherentes en datos estables | P4 |
| A19 | Sin generación | Demostración funciona desde instalación y código fuente Python sin ejecutar generador | P1 |
| A20 | Seguridad de origen | Dependencias del núcleo no incluyen FastAPI, CLI de generación o plataformas externas | P1 |
| A21 | Sin contexto activo | Ejecutar CRUD, explain, cursores o índices reales sin ámbito ni using explícito compatible falla antes de acceder al driver; construcción y compilación funcionan | P2 |
| A22 | Restauración | Al salir normalmente, por excepción o cancelación se restaura el contexto anterior; en ausencia de uno, la ejecución posterior falla | P2 |
| A23 | Tareas independientes | Dos tareas concurrentes pueden activar el mismo OdeemContext o bases distintas sin contaminación; los tokens no se sobrescriben | P2 |
| A24 | Vigencia heredada | Una tarea hija con frame heredado no puede comenzar nuevas operaciones tras cerrar el ámbito; una tarea independiente no se invalida | P2 |
| A25 | Resolución tardía | La misma IR se compila offline y ejecuta en dos contextos distintos; los cursores no migran entre ámbitos | P2 |
| A26 | Sesión transaccional | Operaciones dentro de transaction() usan la sesión activa sin pasarla manualmente; se rechazan concurrencia incompatible, cambio de contexto y ámbito inválido | P2 |
| A27 | Activación sin efectos de esquema | Activar, salir o realizar el primer CRUD no crea ni elimina índices; inspeccionar y aplicar se separan | P4 |
| A28 | Workspace reproducible | El único lockfile permite sincronización bloqueada; cada miembro declara sus dependencias y la raíz no se empaqueta | P0 |
| A29 | Instalación independiente | Wheel y sdist construidas sin fuentes privadas funcionan en entorno limpio; núcleo no importa extensiones ni herramientas de desarrollo | Release |
| A30 | Publicación controlada | Versión/tag/paquete coinciden; artefactos verificados y publicación manualmente autorizada con entorno de release | Release |
| A31 | Contrato estático | Clase declarada comprobable en Pyright y usable en FastAPI; campo/tipo incompatible falla al construir contrato | P0 |
| A32 | Creación | Entrada válida e inputs internos explícitos materializan id/fechas requeridos y devuelven entidad completa sin falsa nulabilidad | P0/P2 |
| A33 | using=db | Resuelve destino explícito en ámbito gestionado, no evade transacción ni ámbito expirado | P2 |
| A34 | Concurrencia | gather/TaskGroup rechazan acceso de tareas hijas a sesión transaccional propietaria | P2 |
| A35 | Streaming | Cierre anticipado, abandono, excepción y cancelación no fugan ámbito ni reanudan cursor inválido | P2/P5 |
| A36 | Modificación atómica | find_one_and_update ejecuta un comando; retorno antes/después y reclamación condicional concurrente correctos | P2 |
| A37 | Go/No-Go | Comparación reproducible y spike con decisión explícita antes de P1 | P0 |

## 16. Plan de implementación

| Fase | Entrega | Puerta de salida |
| --- | --- | --- |
| P0 — Viabilidad | Investigación comparativa primero; workspace mínimo y spikes de campos, contratos y creación | A07, A28, A31, A32 (forma de creación), A37; decisión Go/No-Go antes de P1 |
| P1 — Metadata y contratos | Modelos offline, resolver, descriptores, modelos derivados y validación | A01–A02, A11–A12, A19–A20; suite sin MongoDB |
| P2 — Persistencia inicial | ContextVar, ámbitos, codec, IR, compiler, CRUD explícito, find_one_and_update y sesión | A03–A04, A08–A09, A13–A14, A21–A26, A32–A36 (núcleo); integración real |
| P3 — Estado y concurrencia | Diff parcial por instancia, revisión y replace explícito | A05–A06; casos concurrentes y anidados |
| P4 — Esquema y consultas | Índices e inspección, referencias, conteo y paginación | A10, A15, A18, A27 |
| P5 — Integraciones | Filtros tipados, adaptador FastAPI, herramientas de documentación | A16–A17; pruebas de política y OpenAPI |
| P6 — Extensiones | Migraciones, agregaciones ampliadas y posible generador optativo | ADRs por extensión, requisitos y compatibilidad propias |

### Primera publicación

El primer release experimental se limita a P0–P2: metadatos, contratos, contexto, IR, codec básico, CRUD explícito y modificación atómica. Las transacciones compatibles son garantía del ejecutor. P3–P6 son hoja de ruta posterior; no implementar diff, save(), inspector, referencias avanzadas, FastAPI, migraciones ni codegen para alcanzar el release. Workspace mínimo ahora, pipeline de publicación al acercarse el release.

Antes de publicar: nombre confirmado, LICENSE y NOTICE cuando corresponda, política de contribuciones, objetivos y límites, ejemplos ejecutables, CI de unidad y MongoDB real, resultados de tipado, dependencias declaradas, changelog, instrucciones de seguridad y compatibilidad. Cumplir A29–A30 y seguir el pipeline de las secciones 4.3–4.4. No hay compromiso de fecha.

## 17. Alternatives considered

| Alternativa | Evaluación | Decisión |
| --- | --- | --- |
| Usar un ODM existente o extenderlo | Menor mantenimiento potencial; comparar control y semántica | Investigación obligatoria antes de P1; véase RESEARCH.md |
| Fork de otro ODM | Aprovecha implementación; hereda arquitectura y obligaciones de mantenimiento | No es estrategia inicial |
| PyMongo puro | Máximo control; delega repetición y contratos al consumidor | Usarlo como transporte, no API única |
| ODM completo con framework web | Integraciones rápidas; aumenta superficie y acoplamiento | Rechazado |
| Generación de tipos obligatoria | Inferencia precisa posible; introduce paso previo y artefactos | Rechazado |
| Plugin exclusivo de un analizador | Puede dar precisión; limita portabilidad entre verificadores | No usar como requisito |
| Native core desde el inicio | Potencial velocidad; coste de FFI, wheels y mantenimiento | Aplazado a evidencia |
| Abstracción universal de base de datos | Generaliza la interfaz a costa de semántica BSON | Fuera de alcance inicial |

## 18. Riesgos y decisiones abiertas

| Riesgo | Severidad | Mitigación / decisión |
| --- | --- | --- |
| Tipado de atributos dinámicos | Alta | P0 antes de construir el núcleo; fallback explícito y honesto |
| Pérdida de validadores al derivar | Alta | Pruebas de contrato; restricciones de dependencias entre campos |
| Falsa seguridad por diff | Alta | Definir unidades de cambio, conflictos/revisión y operaciones soportadas |
| Divergencia entre BSON y JSON | Alta | Codec separado y pruebas con servidor real |
| Dependencias cambiantes | Media | APIs públicas, matriz CI, versiones y releases documentados |
| Contexto heredado o expirado | Alta | Scope por activación, restauración, verificación de vigencia, cierre estructurado y pruebas async |
| Crecimiento hacia plataforma | Media | Revisar scope de cada extensión mediante ADR |
| Generador opcional se vuelve indispensable | Media | Ejecutar suite y ejemplos sin generación en CI |
| Rendimiento insuficiente | Desconocida | Baselines representativos antes de optimizaciones |
| Nombre/licencia y mantenimiento | Media | Validar publicación, titularidad, avisos y responsables |

### Semántica pendiente antes de estabilizar APIs

- Lectura de documentos desconocidos/inválidos: estudiar compatibilidad, modo estricto y diagnóstico. `save()` y `replace()` rechazan borrar campos no conocidos ([ADR-0010](adr/0010-guardado-por-instancia-y-revision.md)).
- Codec: Decimal128, UUID y representación, datetimes naive frente a UTC, precisión y tipos desconocidos.
- UniqueIndex sobre texto: normalización y collation explícitas; EmailStr no implica unicidad case-insensitive.
- Read/write concern, read preference y timeout por contexto/operación.
- Paginación estable: implementada en P4 con cursor y desempate por identidad ([ADR-0012](adr/0012-paginacion-por-cursor.md), aceptado).
- Herencia de modelos en una colección: [design doc](design-docs/herencia-en-una-coleccion.md), aceptado.
- Uniones discriminadas de submodelos: [design doc](design-docs/uniones-discriminadas.md), aceptado.
- Política de idioma: propuesta de documentación pública en inglés antes del release y discusiones español/inglés, aplicada en 0.1.0a1 a README, mensajes de error y docstrings. Los documentos de diseño siguen en español.

Cada función nueva se diseña en [`docs/design-docs/`](design-docs/index.md) y se aprueba antes de escribir código. Los ADR
son sólo para decisiones de arquitectura.

ADRs prioritarios:

- ADR-0001 — Modelo de metadatos y ciclo de resolución.
- ADR-0002 — Selector de campos y compatibilidad de verificadores.
- ADR-0003 — Derivación de contratos, nullability y reglas de exposición.
- ADR-0004 — IR, codec y límites del modo raw.
- ADR-0005 — Aislamiento con ContextVar, ciclo de vida de ámbitos, sesiones y semántica de concurrencia.
- ADR-0006 — Índices y política de cambios destructivos.
- ADR-0007 — Licencia, distribución y política de compatibilidad.
- ADR-0013 — Filtros externos (aceptado).
- ADR-0014 — Adaptadores para frameworks (aceptado).
- ADR-0008 — Workspace uv, límites de distribución y estrategia de release independiente.

## 19. Referencias técnicas públicas

- [Python 3.14 — novedades](https://docs.python.org/3.14/whatsnew/3.14.html)
- [Python 3.14 — annotationlib](https://docs.python.org/3.14/library/annotationlib.html)
- [Python 3.14 — contextvars](https://docs.python.org/3.14/library/contextvars.html)
- [Python 3.14 — asyncio tasks y context](https://docs.python.org/3.14/library/asyncio-task.html)
- [PEP 649 — Deferred Evaluation of Annotations](https://peps.python.org/pep-0649/)
- [PEP 749 — Implementing PEP 649](https://peps.python.org/pep-0749/)
- [PEP 827 — Type Manipulation](https://peps.python.org/pep-0827/) (propuesta, no requisito operativo).
- [Pydantic — documentación](https://docs.pydantic.dev/)
- [PyMongo — documentación](https://pymongo.readthedocs.io/)
- [MongoDB — manual](https://www.mongodb.com/docs/manual/)
- [FastAPI — documentación](https://fastapi.tiangolo.com/)
- [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)
- [uv — Workspaces](https://docs.astral.sh/uv/concepts/projects/workspaces/)
- [uv — Build backend](https://docs.astral.sh/uv/concepts/build-backend/)
- [uv — Building and publishing a package](https://docs.astral.sh/uv/guides/package/)
- [uv — GitHub Actions y Trusted Publishing](https://docs.astral.sh/uv/guides/integration/github/#publishing-to-pypi)
- [PyPI — Trusted Publishing](https://docs.pypi.org/trusted-publishers/)

Estas referencias sirven como puntos de validación técnica; no afirman que los ejemplos de API de Odeem estén implementados ni que todas las capacidades previstas estén verificadas para versiones concretas.

## 20. Resolución

La primera implementación no debe arrancar construyendo una plataforma ni una capa nativa. Debe demostrar que un modelo Python validable, sus metadatos públicos y sus contratos derivados pueden producir operaciones MongoDB precisas y seguras en un ámbito explícitamente activado, resuelto y verificado por Odeem al ejecutar.

La propuesta quedará validada mediante el spike y los criterios de aceptación, no mediante promesas de rendimiento o de inferencia. Si una abstracción no mejora la DX de forma demostrable, se simplificará o se eliminará.
