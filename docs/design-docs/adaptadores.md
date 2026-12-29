---
title: Adaptadores para frameworks
description: "odeem-adapters, un módulo y un extra por framework"
author: Claude, para Uriel
created: 2026-12-28
updated: 2026-12-29
status: Implemented
tags:
  - integraciones
---

# Adaptadores para frameworks

- Aprobado por Uriel (2026-12-28)
- Fecha: 2026-12-28
- Evidencia: `packages/odeem-adapters/tests/test_fastapi_adapter.py`, contra MongoDB 8 y FastAPI 0.118, 0.140 y 0.168

## Decisión

**Los adaptadores viven en `odeem-adapters`.** Cada framework es un módulo y un extra: `odeem-adapters[fastapi]` instala
FastAPI, y se importa `odeem_adapters.fastapi`. Otro framework se añade igual, sin crear ni publicar otro paquete.

- Instalar el paquete sin extras no instala ningún framework, e importar un módulo no importa los demás.
- Tampoco depende de `odeem-filters`. El núcleo no importa ninguno de los dos, y una prueba lo comprueba.
- No se usa `odeem[fastapi]`, porque la versión del núcleo quedaría atada a la de los adaptadores, que dependen de él.
- Por ahora sólo hay adaptador para FastAPI. Cada uno nuevo necesita sus pruebas, y se hará cuando alguien lo use.

**El de FastAPI tiene tres funciones:**

```python
app = FastAPI(dependencies=[activate(db)])
add_error_handlers(app)

@query(app, "/notes")
async def search(filters: NoteFilters) -> Page[NotePublic]: ...
```

- `activate()` abre un ámbito por petición y lo cierra cuando la respuesta ha terminado, también en streaming. En
  vez de un contexto acepta una dependencia que lo devuelva, por ejemplo para elegir la base de cada cliente.
- `query()` declara una ruta para el método HTTP `QUERY`. FastAPI ya lo recibe con `api_route(methods=["QUERY"])`, pero
  no tiene `@app.query()` y omite el cuerpo en OpenAPI. Además cumple el RFC 10008: responde 400 si falta
  `Content-Type`, 415 si no es JSON, y anuncia `Accept-Query`.
- `add_error_handlers()` responde 404 a `NotFoundError`, 409 a `StaleDocumentError` y 422 a `InvalidCursorError`, sin
  nombrar modelos ni campos. Es una llamada aparte porque no toda aplicación quiere ese 404. Cualquier otro error de
  Odeem sigue siendo un 500: es un fallo del programa, no de la petición.
- Los contratos, los filtros y `Page[Contrato]` ya funcionan en FastAPI sin adaptador. No se generan rutas, y la
  autorización sigue siendo de la aplicación.

## Consecuencias

- `query()` añade `"QUERY"` a `fastapi.openapi.constants.METHODS_WITH_BODY`, que afecta a todo el proceso: también
  documenta el cuerpo de otras rutas `QUERY`. Se prefiere a escribir el esquema aparte, porque así FastAPI resuelve
  los nombres repetidos. Cuando FastAPI lo admita, esa línea sobra.
- OpenAPI tiene la operación `query` desde la versión 3.2, y FastAPI declara 3.1. La aplicación debe poner
  `app.openapi_version = "3.2.0"`.
- Hace falta FastAPI 0.118 o posterior: antes, las dependencias con `yield` se cerraban antes de enviar la respuesta,
  y un streaming fallaría con `ExpiredContextError`.
- Las `BackgroundTasks` se ejecutan dentro del ámbito de su petición. Una tarea creada con `asyncio.create_task` que
  sobreviva a la petición debe activar el suyo; si no, falla con `ExpiredContextError`.

## Rendimiento

CPU por petición, sin red, en microsegundos (mínimo de 9 series de 500):

| Ruta vacía con esta dependencia | µs |
| --- | --- |
| Ninguna | 32,6 |
| Una con `yield` que no hace nada | 62,2 |
| `activate(db)` | 65,9 |
| `activate(dependencia)` | 73,2 |

Casi todo es lo que FastAPI cobra por cualquier dependencia con `yield`; el ámbito añade unos 4 µs.

| Ruta `QUERY` con un filtro de dos condiciones | µs |
| --- | --- |
| `api_route(methods=["QUERY"])` | 58,2 |
| `query()` | 60,2 |
