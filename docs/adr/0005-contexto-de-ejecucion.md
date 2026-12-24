# ADR-0005 — Contexto de ejecución

- Estado: aceptado por Uriel (2026-12-24)
- Fecha: 2026-12-24
- Evidencia: [P0-RESULTS.md](../research/P0-RESULTS.md), R3

## Decisión

- `OdeemContext` sólo guarda la base. Cada activación crea un `Scope` con su vigencia, su tarea y, si procede,
  su sesión; ese objeto es el valor del `ContextVar`.
- El destino se resuelve al ejecutar. Sin ámbito hay error; nunca se elige una base por defecto.
- Al salir se impiden operaciones nuevas, se cierran los cursores, se espera lo que está en curso y se
  restaura el ámbito anterior. Si el bloque termina con error, no se espera.
- Una transacción pertenece a la tarea que la abre. Se rechazan otras tareas, otro contexto y el
  anidamiento. La topología se comprueba antes de escribir.
- `using=db` sólo suple la ausencia de ámbito.
- Hay dos formas de activar: `async with db:` y `async with db.scope():`. La segunda es de un solo uso y se
  cierra correctamente aunque la salida ocurra en otra tarea.
- La clase se llama `OdeemContext` para no confundirse con `contextvars.Context` ni con el `Context` de otras
  bibliotecas, como Typer.

## Consecuencias

- El mismo `OdeemContext` se puede activar a la vez en muchas tareas.
- En generadores y dependencias con `yield` se debe usar `db.scope()`.

## Riesgo aceptado

Un generador asíncrono que activa un contexto lo deja visible a su llamador mientras está suspendido. Es
una propiedad de `ContextVar` en Python. Al cerrarse el generador, el ámbito queda invalidado.
