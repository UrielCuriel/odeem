---
title: Agregaciones
description: Resumir documentos dentro de MongoDB con un resultado tipado y validado
author: Claude, a petición de Uriel
created: 2026-12-29
updated: 2026-12-29
status: In Review
tags:
  - núcleo
  - consultas
  - P6
---

## 🎯 Objetivo

Contar, sumar y agrupar documentos en el servidor, con el mismo tipado, contexto y validación que ya tiene `find()`.

---

## ✅ Goals

- Declarar qué se agrupa y qué se calcula, sin nombres de campo como texto.
- Que Pyright, mypy y ty comprueben el resultado sin plugin.
- Fallar cuando MongoDB daría un resultado incorrecto sin avisar.
- Ejecutar un pipeline escrito a mano sin perder el filtro tipado, la base activa ni la transacción.
- Gastar en el cliente menos CPU que Beanie en la misma agregación, y no encarecer las demás operaciones.

## 🚫 Non-Goals

- Tipar todo el lenguaje de agregación de MongoDB (`$lookup`, `$facet`, ventanas, expresiones).
- Escribir en colecciones desde un pipeline (`$out`, `$merge`).
- Resolver relaciones: para eso están `Ref` y `load_refs()`.
- Que un cliente externo decida qué se agrupa. Sería una extensión de `odeem-filters`, con su propio diseño.

---

## 🧠 Background

Hoy hay que usar PyMongo directamente. Se pierden tres cosas: los nombres y tipos comprobados, la validación del resultado
y la transacción activa, porque Odeem no expone su sesión. La otra opción es leer los documentos y sumar en Python. Con
1000 pedidos de 50 líneas, eso tardó 124 ms, frente a 17 ms agrupando en el servidor.

[DESIGN.md](../DESIGN.md) lo prevé en P6: «pipelines explícitos y un modelo de resultado».

MongoDB tiene además comportamientos que no dan error y sí un dato equivocado:

- Sumar un campo que está dentro de una lista da 0.
- Al agrupar por varios campos, `null` y la clave ausente pueden formar grupos distintos.
- Desplegar una lista (`$unwind`) repite los campos del documento, así que su total se suma varias veces.

### Alternativas consideradas

| Alternativa | A favor | En contra |
| --- | --- | --- |
| **Clase que declara el resultado** (propuesta) | Tipada sin plugin; reutilizable, y sirve como respuesta de una API | Hay que declarar una clase por informe |
| Métodos encadenados: `.group_by(x).sum(y)` | Breve para un caso suelto | Sin plugin no se puede inferir el tipo de la fila |
| Un método por valor: `.sum(Order.total)` | Muy breve | Un viaje al servidor por cada valor, y no agrupa |
| Sólo pipelines a mano con modelo de resultado | Muy poco código que mantener | Los nombres vuelven a ser texto y no evita los errores silenciosos |

---

## 🧭 Visión General

```mermaid
graph LR
    A["find().where()"] --> B{"¿Cómo se resume?"}
    B -->|"group(Clase)"| C[Etapas generadas y comprobadas]
    B -->|"aggregate(etapas, Modelo)"| D[Etapas escritas a mano]
    C --> E[Base y transacción activas]
    D --> E
    E --> F[Resultado validado]
```

---

## 🔑 API Pública Expuesta

### Grupos

```python
class SalesByDay(Group[Order]):
    day: Attr[datetime] = Order.created_at.trunc("day", ZoneInfo("Europe/Madrid"))
    status: Attr[str] = Order.status.key()
    orders: Attr[int] = count()
    revenue: Attr[Decimal] = Order.total.sum()

rows = await (
    Order.find()
    .where(Order.total.gt(0))          # elige documentos
    .group(SalesByDay)
    .where(SalesByDay.orders.gt(10))   # elige grupos
    .sort(SalesByDay.day.desc())
    .to_list()                         # list[SalesByDay]
)
```

| Declaración | Resultado |
| --- | --- |
| `campo.key()` | Un grupo por valor |
| `campo.trunc("month", zona)` | Un grupo por día, semana, mes, etc. |
| `count()` | Cuántos documentos hay |
| `campo.sum()`, `campo.avg()` | Suma y media de `int`, `float` o `Decimal` |
| `campo.min()`, `campo.max()` | Valor menor y mayor |

Sin ninguna clave hay un solo grupo con todo. Si ningún documento cumple el filtro, no hay grupos.

### Elementos de una lista

```python
class BySku(Group[Order], unwind=Order.lines):
    sku: Attr[str] = Order.lines.at(Line.sku).key()
    quantity: Attr[int] = Order.lines.at(Line.quantity).sum()
```

### Pipeline escrito a mano

```python
await Order.find().where(Order.status.eq("paid")).aggregate(stages, Report).to_list()
```

---

## ⚙️ Diseño Detallado

### Invariantes y contratos

- El tipo declarado coincide con el del cálculo. Lo comprueba el verificador y, además, falla al definir la clase.
- Un campo dentro de una lista sólo se puede usar si esa lista es la de `unwind=`.
- `null` y la clave ausente son siempre el mismo grupo, en cualquier versión de MongoDB admitida.
- Un `null` que el tipo no admite, o una suma que no cabe en 64 bits, falla. Nunca se devuelve un valor aproximado.
- Un campo `Internal()` no aparece en un grupo salvo con `internal=True`, como en los contratos.
- Un valor del usuario nunca se convierte en operador ni en ruta de un campo.
- Compilar no necesita conexión. La base y la transacción se resuelven al ejecutar.
- Un modelo con `Kind()` agrupa sólo sus documentos.
- Una entidad leída con un pipeline no admite `save()`: las etapas pueden haberla cambiado.
- En un pipeline a mano, Odeem no comprueba las etapas. Sí rechaza `$out` y `$merge`.

### Rendimiento

Los tipos se resuelven una vez por clase, no por fila. Agrupar no añade nada a las lecturas y escrituras actuales. Se mide
contra PyMongo con Pydantic y contra Beanie, que son la referencia del resto del proyecto.

---

## 🧩 Decisiones propuestas

- **`unwind=` es explícito.** Desplegar la lista al ver un campo suyo sería más corto, pero multiplicaría los totales del
  documento sin que se vea en el código.
- **Se agrupa lo guardado.** Si a un documento le falta un campo, cuenta como `null`, aunque el modelo tenga un valor por
  defecto. `find()` sí aplica ese valor, así que pueden diferir; aplicarlo también aquí ocultaría datos sin migrar y no es
  posible con valores que se generan en Python.
- **Las semanas empiezan en lunes y la zona horaria es UTC** si no se indica otra. MongoDB usa el domingo.
- **Va en el núcleo y no en un paquete aparte.** Usa los campos, el contexto y el codec, y no añade dependencias.

### Preguntas para Uriel

1. **¿Declarar el resultado como clase?** Es la decisión que fija lo demás. Propongo que sí, por el tipado.
2. **¿Entran las dos vías, o sólo una?** Propongo ambas: los grupos cubren lo habitual y el pipeline evita tener que ampliar
   el constructor para cada caso.
3. **¿Falta algún cálculo que uses a menudo?** Quedan fuera contar valores distintos, reunir valores en una lista, y el primero
   o el último según un orden. Se pueden añadir después sin romper nada.

---

## 📌 Consideraciones

- `Order.address.at(Address.city)` parece un `str` aunque la dirección pueda ser `null`. Hace falta una forma de decirlo;
  propongo `nullable()`.
- El resultado se carga entero en memoria. No hay `stream()`.
- `FieldRef` gana métodos que sólo sirven dentro de un `Group`, y aparecen en el autocompletado de cualquier campo.

---

## 🔗 Referencias de Implementación

- **[PR 37](https://github.com/UrielCuriel/odeem/pull/37)**: código escrito antes de este documento. Está en espera y se
  cambiará o se cerrará según lo que se apruebe aquí. De él salen las medidas: 1,26 veces la CPU de PyMongo con Pydantic,
  frente a 1,42 de Beanie.
