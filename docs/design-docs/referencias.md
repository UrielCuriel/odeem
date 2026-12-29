---
title: Referencias explícitas
description: "Ref y load_refs(), sin consultas ocultas"
author: Claude, para Uriel
created: 2026-12-25
updated: 2026-12-29
status: Implemented
tags:
  - consultas
---

# Referencias explícitas

- Aprobado por Uriel (2026-12-28)
- Fecha: 2026-12-25
- Evidencia: `packages/odeem/tests/test_refs.py`, contra MongoDB 6 y 8 (A15)

## Decisión

```python
class Member(Model):
    id: Attr[Annotated[Id, Generated()]]
    user: Attr[Ref[User]]

member = await Member.insert(Member(id=ObjectId(), user=Ref.to(user)))
members = await Member.find().where(Member.user.eq(Ref(User, user_id))).to_list()
users = await load_refs(m.user for m in members)   # una sola consulta
users.get(members[0].user)                         # None si el usuario no existe
```

- `Ref[User]` guarda sólo el identificador, con el tipo que declara `User.id`. No es un `DBRef`.
- Un campo `Ref` siempre contiene un `Ref`. No se convierte en la entidad según cómo se consulte, y leerlo
  nunca lanza otra consulta.
- Pyright, mypy y ty distinguen `Ref[User]` de `Ref[Team]`. El identificador en sí (`ref.id`) queda como `Any`,
  porque Python no permite deducir su tipo desde el modelo; se comprueba al construir la referencia.
- En JSON es el identificador, así que un contrato con `Ref[User]` recibe y devuelve un texto o un número.
- Admite `Ref[X] | None`, listas, submodelos, el propio modelo y modelos definidos más abajo.

## Consecuencias

- No hay claves foráneas ni borrado en cascada. Una referencia puede apuntar a algo que ya no existe, y
  `load_refs()` la omite del resultado en vez de fallar.
- `load_refs()` recibe referencias a un solo modelo y devuelve entidades completas. Para proyectar un
  contrato se consulta el modelo directamente con `in_`.
- `$lookup` y las vistas expandidas quedan para después.
