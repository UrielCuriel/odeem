---
title: Índices declarados e inspección
description: "Índices declarados en el modelo y comparación de sólo lectura con MongoDB"
author: Claude, para Uriel
created: 2026-12-25
updated: 2026-12-29
status: Implemented
tags:
  - indices
---

# Índices declarados e inspección

- Aprobado por Uriel (2026-12-28)
- Fecha: 2026-12-25
- Evidencia: `packages/odeem/tests/test_indexes.py`, contra MongoDB 6 y 8 (A10 y A27)

## Decisión

```python
class Note(Model, collection="notes"):
    ...

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        return (
            Index(cls.author.asc(), cls.created_at.desc()),
            Index(cls.title.asc(), name="open_title", unique=True, where=cls.open.eq(True)),
        )

async with db:
    plan = await Note.inspect_indexes()
```

- Los índices se declaran con referencias tipadas, en un método porque los campos aún no existen dentro del
  cuerpo de la clase. `UniqueIndex()` sigue valiendo para el caso de un solo campo, también en un submodelo.
- `declared_indexes(Note)` valida sin conexión: nombres repetidos, claves ajenas, TTL sobre algo que no es una
  fecha y filtros parciales que MongoDB no admite. Dos índices con las mismas claves y distinto filtro son
  válidos, pero necesitan nombres distintos.
- `inspect_indexes()` sólo lee. Clasifica cada índice:

| Estado | Significado |
| --- | --- |
| `missing` | No existe y se puede crear |
| `equivalent` | Existe con la misma definición, aunque tenga otro nombre |
| `different` | Existe con otras opciones; MongoDB rechazaría crear el declarado |
| `conflict` | Otro índice, con otras claves, ocupa el nombre |
| `additional` | Existe y no está declarado; puede ser de otra aplicación |

- Lo que no se puede comparar aparece en `unverified` en vez de darse por bueno.

## Crear índices

Odeem no los crea. Quien quiera hacerlo pasa lo ausente al driver, tras revisarlo:

```python
await db.database["notes"].create_indexes([c.declared.to_pymongo() for c in plan.missing if c.declared])
```

Un aplicador propio queda para después, con confirmación para lo destructivo.

## Consecuencias

- `indexes` e `inspect_indexes` pasan a ser nombres reservados en un `Model`.
- Sólo hay claves ascendentes y descendentes. Los índices de texto, geoespaciales o hash salen como
  `additional`.
- `UniqueIndex()` sobre un campo que puede faltar o ser `null` admite un solo documento sin valor, como en
  MongoDB. Para permitir varios hace falta un índice parcial.
