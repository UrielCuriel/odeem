# Primer benchmark de rendimiento

- **Fecha:** 2026-12-25
- **Código medido:** Odeem en `4f7d3a1` (P0 a P3, con `save()`)
- **Script:** [`benchmarks/run.py`](../../benchmarks/run.py) · **Datos:** [`benchmarks/results/`](../../benchmarks/results/)

Este informe es el punto de partida. El [PR 11](https://github.com/UrielCuriel/odeem/pull/11) redujo el coste de lectura que se describe aquí. Las cifras actuales están en [RENDIMIENTO.md](RENDIMIENTO.md).

## Resultado

Odeem cuesta poco en operaciones de un documento y demasiado al leer listas, sobre todo con modelos embebidos.

- **Un documento:** entre 1,2 y 1,5 veces la CPU de la referencia, igual o menos que Beanie.
- **Leer 1000 documentos pequeños:** 2,8 veces Pydantic, parecido a Beanie (2,6).
- **Leer 100 documentos con 50 embebidos cada uno:** 7,5 veces Pydantic. Beanie cuesta 1,2, y 5,5 si además guarda el estado para detectar cambios, que es lo que Odeem hace siempre.

El coste de esa lectura no está en Pydantic ni en el driver. Sin contar el driver, más del 90 % se va en dos pasos propios de Odeem: `decode`, que traduce los nombres y tipos de BSON, y `remember`, que prepara lo que `save()` necesita después. Ambos vuelven a inspeccionar los tipos en cada elemento.

## Comparación

CPU del cliente en µs por operación. Es la mediana de 30 rondas, y de esa mediana se da el rango en tres ejecuciones. Entre paréntesis, las veces que supone sobre la referencia, que es PyMongo con un modelo Pydantic escrito a mano.

| Operación | PyMongo, dict | PyMongo + Pydantic | Odeem | Beanie 2.4.0 | Beanie con estado |
| --- | --- | --- | --- | --- | --- |
| Leer uno por id | 240 a 269 | 247 a 313 | 370 a 407 (1,3 a 1,5) | 376 a 445 (1,3 a 1,5) | 411 a 477 (1,5 a 1,7) |
| Leer 1000 pequeños | 2329 a 2473 | 4615 a 4791 | 13 351 a 13 628 (2,8 a 2,9) | 11 957 a 12 485 (2,6) | 34 683 a 36 742 (7,5 a 7,7) |
| Leer 100 con 50 embebidos | 2162 a 2248 | 5173 a 5197 | 38 744 a 39 523 (7,5 a 7,6) | 6054 a 6237 (1,2) | 28 161 a 28 704 (5,4 a 5,5) |
| Leer 2 campos de 1000 | 1057 a 1134 | 1968 a 2053 | 3445 a 3547 (1,7 a 1,8) | 4729 a 4832 (2,3 a 2,4) | — |
| Validar e insertar uno | 353 a 358 | 384 a 409 | 481 a 500 (1,2 a 1,3) | 630 a 652 (1,6) | — |
| Cambiar un campo sin leer | 357 a 369 | — | 436 a 458 (1,2, sobre dict) | 433 a 458 (1,2, sobre dict) | — |
| Leer, cambiar y guardar | 735 a 747 | 759 a 769 | 1028 a 1063 (1,4) | — | 1253 a 1293 (1,7) |

Tiempo total, con el servidor en la misma máquina: mediana y p95 en ms de la primera ejecución. Con un servidor remoto, la red se suma por igual a todas las columnas y las diferencias relativas bajan.

| Operación | PyMongo + Pydantic | Odeem | Beanie 2.4.0 | Beanie con estado |
| --- | --- | --- | --- | --- |
| Leer uno por id | 0,36 / 0,72 | 0,53 / 0,85 | 0,54 / 0,86 | 0,59 / 0,95 |
| Leer 1000 pequeños | 5,5 / 6,0 | 14,2 / 14,8 | 13,0 / 14,1 | 35,7 / 38,8 |
| Leer 100 con 50 embebidos | 5,7 / 6,2 | 39,3 / 40,8 | 6,7 / 7,3 | 29,3 / 29,9 |
| Leer 2 campos de 1000 | 2,8 / 3,1 | 4,3 / 4,6 | 5,5 / 5,9 | — |
| Validar e insertar uno | 0,99 / 1,70 | 1,10 / 1,75 | 1,28 / 1,89 | — |
| Cambiar un campo sin leer | 1,12 / 2,17 (dict) | 1,18 / 2,22 | 1,18 / 2,17 | — |
| Leer, cambiar y guardar | 1,75 / 2,67 | 2,10 / 3,06 | — | 2,38 / 3,20 |

## Dónde se va el tiempo de Odeem

CPU en µs por documento, sin conexión. El documento grande lleva 50 embebidos.

| Paso | Pequeño | Grande |
| --- | --- | --- |
| Leer: `decode` | 5,6 a 5,9 | 161 a 170 |
| Leer: validar con Pydantic | 1,8 a 1,9 | 23 a 24 |
| Leer: `remember` | 0,9 a 1,0 | 144 a 150 |
| *Leer con Pydantic solo, como referencia* | *1,5* | *16 a 18* |
| Escribir: `encode` | 9,3 a 9,8 | 122 a 129 |
| *Escribir con `model_dump`, como referencia* | *1,7 a 1,9* | *10 a 11* |

Compilar un filtro por id cuesta entre 7 y 8 µs, y una actualización de un campo unos 12 µs: no es un problema.

Como prueba, sin tocar el código de Odeem, memoricé la inspección de tipos (`_container` y `embedded_in`). En el documento grande, `decode` bajó de 159 a 74 µs y `remember` de 139 a 51 µs, con el mismo documento decodificado. Falta más que eso para acercarse a Pydantic: lo siguiente sería calcular una sola vez por modelo qué campos necesitan conversión y saltarse los demás.

## Cómo se midió

- **CPU y no sólo reloj.** El tiempo de CPU es el del proceso cliente, así que no incluye MongoDB. Es la cifra que compara las bibliotecas.
- **Mismas condiciones.** Todas las variantes usan el mismo proceso, cliente, documentos y restricciones, con una base de datos cada una. En cada ronda se turnan en orden aleatorio y la primera ronda se descarta.
- **Mismo resultado.** Antes de medir, el script comprueba que todas devuelven y guardan lo mismo, y se detiene si no.
- **Beanie con estado** es `use_state_management`, que Beanie necesita para enviar sólo lo que cambió. Se mide aparte porque es opcional.
- **Entorno:** Python 3.14.6, Pydantic 2.14.4, PyMongo 4.20.3, MongoDB 8.3.18 en Docker como replica set de un nodo, Linux, 4 CPU Intel Xeon a 2,1 GHz en una máquina virtual.

## Límites

- Una sola máquina virtual, con cliente y servidor compartiendo CPU. Las proporciones se repiten entre ejecuciones; los valores absolutos cambiarán en otra máquina.
- No hay concurrencia, transacciones ni medida de memoria.
- No hay escrituras en bloque, que pide [DESIGN.md §14](../DESIGN.md): Odeem todavía no tiene `insert_many`.
- `PyMongo + Pydantic` guarda el campo que el código sabe que cambió, sin validarlo ni detectarlo. Odeem hace las dos cosas.
- No sirve como control en la CI: las máquinas compartidas varían demasiado para fallar por un umbral pequeño.

## Repetirlo

Con MongoDB iniciado y `ODEEM_MONGO_RS` definida como en [CONTRIBUTING.md](../../CONTRIBUTING.md); tarda unos 50 segundos:

```bash
uv run --with beanie==2.4.0 python benchmarks/run.py --json resultado.json
uv run python benchmarks/run.py --offline  # sólo los pasos sin conexión
```
