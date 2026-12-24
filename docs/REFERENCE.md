---
title: Odeem — Project Reference
version: 0.4.0-draft
date: 2026-12-24
status: Draft
language: es
license_intent: Apache-2.0
---

# Odeem

> **One model. Many forms.**
>
> The metadata-first ODM for modern Python.

Odeem es una biblioteca de mapeo objeto-documento para MongoDB, diseñada desde cero para Python moderno. Su propósito es mejorar la experiencia de desarrollo mediante modelos declarativos, metadatos públicos, consultas explícitas y contratos derivados de una misma definición semántica.

Este documento establece la identidad, el alcance y los compromisos del proyecto. El [Design Document](DESIGN.md) desarrolla la arquitectura; [RESEARCH.md](RESEARCH.md) establece las pruebas previas. Ambos documentos comparten la línea base 0.4.0-draft; posteriores revisiones pueden avanzar independientemente y no corresponden a versiones de paquetes. Ambos son documentos vivos: describen una intención de diseño, no una biblioteca ya publicada ni una API implementada.

## 1. Identidad

| Propiedad | Definición |
| --- | --- |
| Nombre | Odeem |
| Pronunciación | O-deem; inspirado en la pronunciación de ODM, con un guiño a Odín. |
| Naturaleza | Biblioteca OSS, no plataforma. |
| Público objetivo | Desarrolladores Python que trabajan con MongoDB y valoran seguridad, legibilidad y ergonomía. |
| Python mínimo | 3.14. |
| Base de datos inicial | MongoDB. |
| Dependencias principales | Pydantic v2 y PyMongo; versiones concretas por validar. |
| Licencia objetivo | Apache License 2.0. |
| Dirección técnica | Python-first, metadata-first, contract-first, explicit-first. |

El nombre de distribución y el espacio de importación propuestos son `odeem`. Su disponibilidad registral y en índices de paquetes deberá comprobarse antes de publicar.

## 2. El problema

La persistencia y la exposición de datos suelen exigir varias representaciones de una misma entidad: documentos, modelos de creación, actualizaciones parciales, respuestas, proyecciones, esquemas BSON e interfaces de consulta. Que estas representaciones sean distintas es correcto; que deban repetir manualmente sus tipos, restricciones y nombres de campo no lo es.

Otros problemas recurrentes son:

- Metadatos que solo se conocen después de conectar la aplicación a la base de datos.
- Incompatibilidades al alternar entre consultas de alto nivel y operaciones del driver.
- APIs aparentemente tipadas que aceptan campos inexistentes o valores incompatibles sin advertencia.
- Reemplazos completos accidentales, actualizaciones silenciosamente descartadas y reglas de escritura inconsistentes.
- Dependencia de estado global por modelo y referencias con carga implícita.
- Índices declarados que no coinciden con los existentes.
- Pruebas que necesitan una base incluso para comprobar validación o compilación de una consulta.

Odeem no parte de la premisa de que todos los problemas se solucionan con más abstracciones. Su propuesta es que las abstracciones esenciales sean consultables, coherentes y pequeñas.

## 3. Visión

**Definir una entidad una vez, declarar explícitamente sus diferentes representaciones y utilizar el mismo conocimiento semántico en todas las operaciones compatibles.**

Una entidad puede definir la identidad, los tipos, los nombres de persistencia, restricciones, referencias, reglas de escritura y campos internos. Los contratos derivados eligen qué información está disponible en cada frontera; no es necesario copiar las definiciones de campo.

La fuente de verdad es la declaración del dominio y sus contratos explícitos, no la colección BSON, la documentación HTTP ni el código generado. El motor de metadatos transforma esas declaraciones en descriptores inspeccionables. La infraestructura decide cómo ejecutarlos, sin reconstruir la semántica a partir de cadenas y diccionarios.

Una sola definición no implica una sola clase para todos los propósitos. Una contraseña de entrada y su hash persistido son conceptos distintos. Una política de autorización o una operación de negocio no se deduce de una lista de campos.

## 4. Principios fundamentales

| Principio | Compromiso |
| --- | --- |
| Metadata-first | Los metadatos son una API pública y documentada, independiente de la conexión. |
| Domain-first | Los modelos y contratos no deben depender de un framework web o de una instancia activa de MongoDB. |
| Python-first | El flujo normal es escribir Python, importar y ejecutar. No hay compilación ni generación de código obligatorias. |
| Contract-first | Las fronteras de lectura y escritura se declaran explícitamente, con selección positiva de campos. |
| Type-aware | Usar tipado estático donde sea fiable y validación en ejecución donde la inferencia no sea posible. Las limitaciones se documentan. |
| Explicit over implicit | Activar el contexto de ejecución es explícito; resolverlo dentro del ámbito activo es responsabilidad de Odeem. Referencias, transacciones y reemplazos son deliberados. |
| Safe by default | Rechazar escrituras contradictorias y no ocultar fallos, degradaciones transaccionales o inconsistencias de esquema. |
| Composable | El motor de metadatos es reutilizable; las integraciones consumen interfaces públicas. |
| Progressive abstraction | El escape hacia PyMongo existe, con límites de garantías explícitos. |
| Performance by evidence | Medir antes de optimizar. Python puro es la implementación inicial. |
| Open source | Licencia permisiva, decisiones técnicas públicas y participación externa mediante procesos de revisión. |

La DX se evalúa por la cantidad de conocimiento que debe mantener el desarrollador, la previsibilidad del comportamiento y la claridad de los errores, no por la cantidad de funcionalidades incluidas.

## 5. Qué es y qué no es Odeem

### Núcleo

- Modelos Pydantic y metadatos públicos de campos, tipos, aliases, referencias e índices.
- Contratos y proyecciones derivados, independientes de HTTP.
- Contextos de ejecución delimitados, gestionados internamente por Odeem, aislados entre tareas y compatibles con múltiples bases. Sin registro ni vinculación obligatorios por modelo.
- Consultas, orden, proyección y actualizaciones compilables sin conexión.
- Codificación BSON, CRUD asíncrono, sesiones y control de concurrencia.
- Referencias mediante identidad, sin resolución implícita.
- Declaración, inspección y comparación de índices.
- Errores específicos y comandos inspeccionables.
- Herramientas de pruebas para compilación y MongoDB real.

### Extensiones independientes, posteriores y optativas

- Filtros externos y un adaptador delgado para FastAPI.
- Herramientas de evolución de esquemas y migraciones.
- Generación de stubs o código para complementar el análisis estático.
- Soporte adicional de agregaciones, relaciones y otros casos demostrados de uso.

### Fuera de alcance

- Framework web, generador universal de APIs o de paneles administrativos.
- Identidad, autenticación, autorización general y RBAC.
- Servidor MCP, BI, notebooks y workflows.
- Cola de tareas propia en el núcleo. Una extensión futura requeriría justificación y diseño independientes.
- Abstracción de múltiples motores como objetivo inicial.
- Compatibilidad idéntica con otros ODMs.
- Un compilador obligatorio o núcleo nativo obligatorio.

## 6. Experiencia de desarrollo deseada

Los siguientes ejemplos son bocetos de API, no código que hoy pueda importarse. Los nombres exactos, la ergonomía del selector tipado y las firmas son decisiones sujetas al prototipo descrito en DESIGN.md.

### Una definición reutilizable

```python
from datetime import datetime
from typing import Annotated
from pydantic import EmailStr
from odeem import (
    Attr, Model, Contract, Id, Generated, UniqueIndex,
    Internal, CreatedAt, UpdatedAt,
)

class User(Model):
    id: Attr[Annotated[Id, Generated()]]
    name: Attr[str]
    email: Attr[Annotated[EmailStr, UniqueIndex()]]
    password_hash: Attr[Annotated[str, Internal()]]
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]
```

La forma principal candidata para fronteras estáticas es una clase declarada que Odeem verifica contra el modelo. Repite la selección y las anotaciones que exige el análisis estático, pero no restricciones, aliases ni validadores compatibles.

```python
class UserCreate(Contract[User]):
    name: str
    email: EmailStr

class UserPublic(Contract[User]):
    id: Id
    name: str
    email: EmailStr
    created_at: datetime

# Forma dinámica: validación runtime, no inferencia estática garantizada.
UserPatch = User.contract(include=("name", "email"), partial=True)
```

El estado persistido conserva identidad y fechas requeridas. Un contrato de creación excluye valores administrados; la inserción devuelve una entidad completa validada. Los datos de negocio adicionales obligatorios, como un hash, se suministran mediante una acción o contrato interno explícito, no se inventan. Los detalles de `Contract[T]` y la materialización se probarán en P0.

La atribución de identidad, los campos generados y cualquier transformación de negocio siguen teniendo un responsable explícito. Los contratos externos deben rechazar campos no declarados y nunca heredan nuevas propiedades públicas automáticamente.

### Consulta explícita

```python
db = OdeemContext(client["example"])

query = User.find().where(User.email.eq("person@example.org"))
command = query.compile()  # no requiere contexto activo ni conexión

async with db:
    users = await query.to_list()
```

El modelo y la consulta no guardan la conexión. Odeem resuelve el contexto activo al ejecutar una operación de persistencia; si no existe o ha expirado, rechaza la operación antes de acceder al driver, salvo la alternativa explícita gestionada `await query.to_list(using=db)` para ausencia de ámbito. No puede evadir transacciones ni revivir ámbitos expirados.

### Contexto de ejecución

**Models are defined, not initialized. The context belongs to execution, not the model.**

Los modelos se definen sin inicializar una conexión. No hay un registro central obligatorio ni un paso de vinculación manual de cada modelo. La activación explícita de un ámbito mediante `async with db` es suficiente, y la selección del contexto dentro del ámbito es estado ambiental delimitado por tarea, no una conexión global almacenada en el modelo.

```python
async with production:
    users = await User.find().to_list()

    async with development:
        other_users = await User.find().to_list()

    # El contexto anterior se restaura automáticamente.
    more_users = await User.find().to_list()
```

La activación no crea índices ni ejecuta migraciones. Las operaciones de esquema son deliberadas y requieren un contexto activo. Las transacciones se activan dentro de un contexto, sin propagar sesiones manualmente.

La implementación utilizará `ContextVar` y un control explícito de la vigencia de cada ámbito; no basta con que una variable tenga valor. Los ámbitos anidados se restauran ante errores o cancelación; las tareas hijas podrán participar mientras su ámbito sea válido y no compartan indebidamente una sesión. La aplicación mantiene el control de la elección de base, autorización y recursos.

## 7. Seguridad y coherencia

- El modelo no es una autorización. Un contrato de salida limita la forma de datos; la aplicación determina quién puede leerlos.
- No se exponen campos internos mediante selección implícita ni mediante cambios posteriores al modelo.
- La actualización parcial distingue un campo ausente de un valor nulo.
- Índices únicos y otras restricciones dependen de su materialización real en MongoDB; declarar un índice no equivale a crearlo.
- El motor no promete integridad referencial relacional ni ejecución exactamente una vez.
- Las operaciones crudas no se deben confundir con las garantías del camino compilado.
- Los errores deben identificar qué operación y qué campo fallaron, sin incluir secretos o valores sensibles indiscriminadamente.

## 8. Política de compatibilidad

El proyecto apunta deliberadamente a Python 3.14+ por estrategia greenfield: priorizar el lenguaje moderno y reducir mantenimiento histórico, aceptando menor adopción inicial. No se afirma que sea técnicamente imposible en versiones anteriores. Se comprobará una matriz de versiones. La compatibilidad se promete únicamente para versiones soportadas y verificadas; no se presumirá soporte automático de versiones futuras de Python, Pydantic, PyMongo o MongoDB.

Utilizar APIs públicas de las dependencias; cuando el comportamiento deseado no pueda obtenerse sin una interfaz privada o inestable, documentar la decisión y evaluar alternativas. Mantener una implementación Python pura como referencia funcional. Optimizaciones nativas solo después de pruebas comparativas.

Los contratos públicos —metadatos, IR documentado, contexto y operaciones— deben tener reglas de compatibilidad versionadas. Durante 0.x, cambios incompatibles se anuncian en el changelog con guía de migración. Al estabilizar la API, se formaliza la política de deprecación y versiones.

## 9. Comunidad y sostenibilidad

Se propone un repositorio público, Apache-2.0, documentación abierta, ejemplos reproducibles, registro de cambios y seguimiento público de decisiones arquitectónicas. Las contribuciones externas se reciben mediante issues, discusiones y pull requests sujetos a alcance, calidad, revisión y licencias compatibles.

No se necesita una plataforma comercial para sostener el objetivo de DX. No se garantiza soporte comercial ni un SLA. No se reutilizará código de procedencia o titularidad incierta; las contribuciones deben ser originales o estar autorizadas para la licencia del proyecto. Antes de publicar se revisarán nombre, dependencias, avisos y licencia.

## 10. Criterio de éxito

La primera versión se considera útil cuando un desarrollador pueda:

1. Crear y validar modelos sin una conexión.
2. Inspeccionar metadatos y compartir reglas semánticas entre contratos, aunque se repitan las selecciones y anotaciones necesarias.
3. Ejecutar el mismo modelo en múltiples ámbitos de contexto, sin registro manual y sin contaminar tareas. Las operaciones fuera de un ámbito activo y sin contexto explícito compatible fallan antes de acceder al driver.
4. Expresar consultas y escrituras legibles con diagnósticos precisos.
5. Probar qué se enviará a MongoDB antes de ejecutar.
6. Ejecutar actualizaciones parciales explícitas y una búsqueda/modificación atómica.
7. Obtener una DX aceptable sin generación obligatoria.

Diff, revisión optimista por instancia, inspección de índices, referencias avanzadas e integraciones se mantienen como hoja de ruta posterior.

No se declarará seguridad estática universal, mejoras de rendimiento ni fecha de lanzamiento hasta contar con evidencia. La comparación de alternativas y el spike P0 con decisión Go/No-Go son prerrequisitos del núcleo; véase [RESEARCH.md](RESEARCH.md).

## 11. Estado

Decisiones de dirección: Python 3.14+, núcleo Python puro, metadatos públicos, contratos separados de identidad y comportamiento, contexto de ejecución explícitamente activado y resuelto por Odeem, generación optativa, apertura a contribuciones y alcance de biblioteca.

Selector de campos: `Attr[T]`, aceptado en [ADR-0002](adr/0002-selector-de-campos.md).

Decisiones pendientes: contratos estáticos, semántica exacta de actualizaciones sobre instancias, implementación y verificaciones del ciclo de vida de los ámbitos, API de integración, versiones soportadas de dependencias y MongoDB, validación de nombre y publicación.

La especificación técnica y los casos de aceptación se mantienen en [DESIGN.md](DESIGN.md).
