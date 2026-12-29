---
title: Herencia en una misma colección
description: Varios modelos en una misma colección, con Kind()
author: Claude, para Uriel
created: 2026-12-28
updated: 2026-12-29
status: Implemented
tags:
  - metadata
---

# Herencia en una misma colección

- Aprobado por Uriel (2026-12-29)
- Evidencia: `packages/odeem/tests/test_inheritance.py`, contra MongoDB 8, y el caso S09 de
  `research/p0/typing/cases/attr.py`

## Decisión

```python
class Event(Model, collection="events"):
    id: Attr[Annotated[Id, Generated()]]
    kind: Attr[Annotated[str, Kind()]]
    user: Attr[str]

class Click(Event, kind="click"):
    x: Attr[int]

await Event.find().to_list()   # cada documento con su clase: Click, View...
await Click.find().to_list()   # sólo los clics
```

**Compartir colección es explícito.** Heredar de un modelo sin `Kind()` sigue como hasta ahora: copia los campos y tiene
su propia colección. Con `Kind()`, las subclases que pasan `kind=` comparten la de la base.

- El tipo se guarda en un campo declarado, con el nombre que se elija. Se puede filtrar, ordenar, indexar y pedir en un
  contrato. No hay un campo oculto con el nombre de la clase, porque renombrarla dejaría documentos sin leer.
- En la subclase, ese campo es un `Literal` con su único valor, que se rellena solo y no se puede cambiar.
- **`Click`** añade `kind = "click"` a todas sus lecturas y escrituras, incluidas `save()` y `replace()`.
- **`Event`** no añade nada, y nunca crea documentos: se inserta un `Click`. Sus actualizaciones respetan los
  `@model_validator` de todas las subclases.
- Un documento de tipo desconocido falla con `UnknownKindError`. Suele ser un módulo sin importar.

**Sólo tienen tipo las clases finales.** Una clase intermedia sin `kind=` sirve para compartir campos, pero no se
consulta, y un modelo con tipo no se puede extender. Así cada documento es de una sola clase. Consultar una clase
intermedia necesitaría la lista de sus subclases, y omitiría sin avisar las que no se hayan importado.

**La subclase no cambia lo que hereda**, salvo el valor por defecto. Las fechas de modificación y la revisión se declaran
en la base. Si no, una escritura desde `Event` guardaría valores inválidos para `Click` o no subiría su revisión.

**Índices.** Los que declara una subclase son parciales: cubren sólo sus documentos. Un `UniqueIndex()` de `Click` no choca
con los documentos de `View`, que no tienen el campo. `inspect_indexes()` da lo mismo desde cualquiera de las clases.

## Alternativas

- **Campo oculto con el nombre de la clase:** menos código, pero ata los datos al nombre y no se ve en los metadatos.
- **Repetir `kind: Attr[Literal["click"]]` en cada subclase:** Pyright y ty lo rechazan, porque cambia el tipo de un
  atributo modificable.
- **Unión de modelos en la consulta, sin clase base:** no hay dónde declarar los índices ni los campos comunes.

## Consecuencias

- La base conoce sus subclases porque se apuntan al definirse. Es el único registro de modelos de Odeem, sólo existe si
  se usa `Kind()` y no guarda ninguna conexión.
- Al construir un `Click` a mano, los verificadores piden `kind="click"`, igual que ya piden `id`. En ejecución no hace
  falta, y con un contrato tampoco.
- Pydantic avisa cuando una subclase vuelve a declarar un campo heredado, porque ve la referencia `Event.kind`. Odeem calla
  ese aviso para los campos heredados, con una metaclase derivada de `type(BaseModel)`.
- Para cambiar el tipo de un documento hay que borrarlo e insertar otro.
- `Event.find().select(...)` proyecta un contrato de `Event`. Proyectar un contrato distinto por tipo queda para después;
  mientras, se leen las entidades y se validan contra una unión de contratos.

## Rendimiento

Los modelos sin `Kind()` leen y codifican igual que antes. Compilar una actualización pasa de 11,1 a 11,9 µs, dentro de
una operación que gasta unos 600 µs de CPU con el servidor.

Los que lo usan, en microsegundos de CPU y sin servidor:

| Paso | Modelo suelto | Un tipo | Modelo base, con dos tipos |
| --- | ---: | ---: | ---: |
| Cargar 1000 documentos de 4 campos | 2437 | 2610 | 2908 |
| Compilar 100 filtros por id | 737 | 819 | — |

`Click.find()` filtra por el tipo. Si se consulta a menudo un solo tipo, conviene un índice que empiece por ese campo o
uno declarado en la subclase; Odeem no crea ninguno.
