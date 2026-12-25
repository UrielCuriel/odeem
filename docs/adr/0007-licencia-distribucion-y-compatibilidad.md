# ADR-0007 — Licencia, distribución y compatibilidad

- Estado: propuesto
- Fecha: 2026-12-24

## Decisión

- Licencia Apache-2.0, como prevé DESIGN.md §3.
- Una sola distribución, `odeem`. El primer release es `0.1.0a1`.
- El README del paquete, los docstrings y los mensajes de error están en inglés. Los documentos de diseño
  siguen en español.
- Los mínimos declarados son versiones con las que pasa la suite:

| Componente | Soportado | Comprobado |
| --- | --- | --- |
| Python | 3.14 o posterior | 3.14.6 |
| Pydantic | 2.12.5 hasta antes de 3 | 2.12.5, 2.13.0, 2.13.5 y 2.14.4 |
| PyMongo | 4.15.2 hasta antes de 5 | 4.15.2 y 4.20.3 |
| MongoDB | 6, 7 y 8 | 6.0.28, 7.0.50 y 8.3.18 |

Pydantic 2.12.0 falla al definir un modelo cuyo `@model_validator` se anota con la propia clase. PyMongo 4.15.2
es la primera versión con binarios para Python 3.14.

## Consecuencias

- La CI ejecuta los mínimos con MongoDB 6, y las versiones del lockfile con MongoDB 7 y 8. No se prueban todas
  las combinaciones, ni clústeres fragmentados.
- Se publica desde GitHub Actions, sin tokens guardados y con aprobación manual ([RELEASING.md](../RELEASING.md)).
- La versión y el changelog salen de las etiquetas de los pull requests; no se editan a mano.
- Durante 0.x cualquier versión puede romper la API; el changelog explica cómo migrar.
