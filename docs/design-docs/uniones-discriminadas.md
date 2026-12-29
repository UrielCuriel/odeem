---
title: Uniones discriminadas de submodelos
description: Campos que contienen uno de varios submodelos
author: Claude, para Uriel
created: 2026-12-28
updated: 2026-12-29
status: Implemented
tags:
  - metadata
---

# Uniones discriminadas de submodelos

- Aprobado por Uriel (2026-12-29)
- Evidencia: `packages/odeem/tests/test_unions.py`, contra MongoDB 8, y el caso S08 de `research/p0/typing/cases/attr.py`

## Decisión

Un campo puede contener uno de varios submodelos, si un campo de ellos dice cuál es:

```python
class Card(Embedded):
    kind: Attr[Literal["card"]] = default("card")
    last4: Attr[str]

class Transfer(Embedded):
    kind: Attr[Literal["transfer"]] = default("transfer")
    iban: Attr[str]

type Method = Annotated[Card | Transfer, Field(discriminator="kind")]

class Order(Model):
    id: Attr[Annotated[Id, Generated()]]
    payment: Attr[Method]
    attempts: Attr[list[Method]]

Order.find().where(Order.payment.at(Card.last4).eq("4242"))
```

- Es la unión discriminada de Pydantic, sin nada propio de Odeem. El discriminador es un campo normal que se guarda en
  MongoDB, con un `Literal` de texto o entero en cada variante y el mismo nombre BSON en todas.
- Una unión sin discriminador se rechaza al definir la clase. Adivinar por la forma del documento puede elegir mal
  sin avisar.
- `at()` recibe un campo de la variante. Pyright, mypy y ty comprueban que pertenece a la unión.
- `metadata()` la describe en `FieldMeta.variants`; `embedded` sigue siendo el submodelo cuando sólo hay uno.
- Leer un documento con un discriminador desconocido falla. No se omite.

**Consultar no añade condiciones; escribir sí.** `at(Card.last4)` es una ruta, `payment.last4`, y así se compila. En
cambio, `update().set(Order.payment.at(Card.last4), ...)` añade al filtro que el pago guardado sea un `Card`. Sin eso
escribiría `last4` dentro de una transferencia, y el documento dejaría de poder leerse.

**`save()`** compara campo a campo si la variante es la misma, y exige que lo siga siendo en MongoDB. Si cambió de
variante, escribe el submodelo entero.

**Contratos.** Un contrato repite la unión, con las variantes o con un contrato por variante, y también necesita el
discriminador. MongoDB recibe las rutas de todos ellos, y Odeem quita de cada elemento lo que su contrato no pide.

## Límites

- `page()` no ordena por un campo dentro de una unión: otra variante puede guardar ahí otro tipo, y MongoDB la saltaría.
- `UniqueIndex()` no se admite dentro de una variante, porque las demás contarían como nulas y chocarían entre sí. Se
  declara un índice parcial en `indexes()`.
- El discriminador no puede ser un miembro de `Enum`: Pydantic no convierte el texto guardado en el miembro cuando el
  tipo es `Literal[Color.RED]`.

## Rendimiento

Tiempo de CPU, en microsegundos. En los modelos sin uniones, las diferencias son de un 2 % o menos, dentro
del ruido de la medición.

| Paso (`benchmarks/run.py --offline`) | Antes | Después |
| --- | ---: | ---: |
| Compilar un filtro por id | 7,44 | 7,49 |
| Compilar una actualización | 12,07 | 12,31 |
| Leer un documento con 50 submodelos (`decode`) | 20,40 | 20,28 |
| Codificarlo | 24,95 | 25,11 |

Con una lista de 50 elementos de dos variantes, leer pasa de 49 a 59 µs. Unos 5 µs son elegir la variante en Odeem
(0,1 µs por elemento) y el resto, la validación de Pydantic. Codificar cuesta lo mismo.
