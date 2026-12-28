# Rendimiento de Odeem 0.1.0a2

- **Fecha:** 2026-12-28
- **Código medido:** `odeem==0.1.0a2`, instalado desde PyPI
- **Tablas completas:** [`benchmarks/results/README.md`](../../benchmarks/results/README.md), generadas de los datos
- **Medición anterior:** [P3-RENDIMIENTO.md](P3-RENDIMIENTO.md), previa a las mejoras de lectura y escritura

## Resultado

La referencia es PyMongo con un modelo Pydantic escrito a mano. Sobre ella, Odeem gasta entre 1,1 y 1,7 veces la CPU, según la operación.

| CPU del cliente | Odeem | Beanie 2.4.0 | Beanie con estado |
| --- | --- | --- | --- |
| Leer uno por id | 1,20x | 1,25x | 1,40x |
| Leer 1000 documentos pequeños | 1,53x | 2,31x | 7,38x |
| Leer 100 documentos con 50 embebidos | 1,45x | 1,16x | 5,05x |
| Leer 2 campos de 1000 documentos | 1,73x | 2,30x | — |
| Validar e insertar uno | 1,10x | 1,61x | — |
| Cambiar un campo sin leer (sobre PyMongo) | 1,23x | 1,29x | — |
| Leer, cambiar un campo y guardar | 1,27x | — | 1,69x |
| Leer una página de 20 tras 5000 documentos | 1,34x | 1,83x | — |
| Leer 100 documentos y los 50 que referencian | 1,52x | 2,28x | — |
| Leer 50 documentos por id a la vez | 1,25x | 1,37x | 1,63x |

Leer uno por id, cambiar un campo y leer 50 a la vez dan casi lo mismo en Odeem y en Beanie: la diferencia cabe en la variación entre ejecuciones.

## Dónde pierde Odeem

- **Muchos embebidos:** Beanie sin estado gasta menos (1,16 frente a 1,45). Odeem traduce nombres y tipos en cada submodelo.
- **Memoria:** una entidad leída con Odeem ocupa más que en las demás variantes: 3,3 kB por documento pequeño, frente a 2,2 kB con Pydantic y 3,1 kB con Beanie con estado. En el documento grande son 46,5, 29,5 y 39,6 kB. Odeem conserva el documento original para que `save()` sepa qué cambió. Leer con un contrato (`select()`) no lo conserva.
- **Leer pocos campos:** es la proporción más alta, 1,73.

## Qué se compara en los casos nuevos

- **Página:** 10 000 documentos con un índice sobre el orden. PyMongo y Pydantic usan un cursor escrito a mano. Beanie no ofrece cursores, así que usa `skip()` y `limit()`, cuyo coste en el servidor crece con la posición: 4,2 ms en total frente a 2,1 de Odeem.
- **Referencias:** PyMongo, Pydantic y Odeem (`load_refs()`) hacen dos consultas. Beanie usa `Link` con `fetch_links=True`, que lo resuelve en el servidor con `$lookup`.
- **Concurrencia:** 50 lecturas con `asyncio.gather` en un proceso. Mide el coste en un solo hilo, no cuánto escala el servidor.
- **Memoria:** bytes por documento que siguen ocupados mientras la aplicación guarda el resultado, medidos con `tracemalloc`.

## Cómo se midió

El método es el de la [medición anterior](P3-RENDIMIENTO.md#cómo-se-midió): mismo proceso, mismos datos, turnos en orden aleatorio, y una comprobación previa de que todas las variantes devuelven y guardan lo mismo. Son tres ejecuciones de 25 rondas.

Hay un cambio, decidido al ver los datos. La máquina alternaba entre dos velocidades, y la mediana caía en una u otra según la ejecución: para una misma operación, la proporción de Odeem iba de 1,13 a 1,51. La CPU se resume ahora con el percentil 10 de cada ejecución, que apenas cambia entre ellas (de 1,46 a 1,54 en ese caso). En las lecturas de listas, este cambio no favorece a Odeem: con la mediana salían proporciones menores, 1,45 y 1,35. Los datos de cada ejecución tienen ambas cifras.

- **Entorno:** Python 3.14.6, Pydantic 2.14.4, PyMongo 4.20.3, MongoDB 8.3.18 en Docker como replica set de un nodo, Linux, 4 CPU Intel Xeon a 2,8 GHz en una máquina virtual. Es otra máquina que la del 25 de diciembre: compara las proporciones, no los tiempos.
- **Sin medir:** escrituras en bloque, transacciones, varios procesos y un servidor remoto.

## Formato de los datos

`benchmarks/results/latest.json` es lo que deben leer otros programas. `format` cambia sólo si un lector tiene que adaptarse.

| Clave | Contenido |
| --- | --- |
| `format`, `date`, `runs`, `environment` | Versión del formato, fecha, número de ejecuciones, y versiones y máquina |
| `variants[]` | `id` estable y `label` para mostrar, en orden |
| `scenarios[]` | `id` estable, `title`, `documents` por operación, `reference` (`id` de la variante con la que se compara) y `variants` |
| `scenarios[].variants.<id>` | `cpu_us`, `cpu_ratio` sobre la referencia, `wall_us` (p50) y `wall_p95_us` |
| `memory_per_document[]` | Como `scenarios[]`, con `kept_bytes` y `peak_bytes` |

Cada cifra es `{median, low, high}` entre las ejecuciones. Los tiempos son µs por operación, no por documento. Una variante que no aplica a un caso no aparece en él, y pueden añadirse casos y variantes sin cambiar `format`.

## Repetirlo

Con MongoDB iniciado como en [CONTRIBUTING.md](../../CONTRIBUTING.md). Cada ejecución tarda unos dos minutos, y deben ir una tras otra:

```bash
for n in 1 2 3; do
  uv run --no-project --python 3.14 --with odeem==0.1.0a2 --with beanie==2.4.0 \
    python benchmarks/run.py --rounds 25 --seed $n --json benchmarks/results/odeem-0.1.0a2/run-$n.json
done
python benchmarks/summarize.py benchmarks/results/odeem-0.1.0a2/run-*.json \
  --json benchmarks/results/latest.json --markdown benchmarks/results/README.md
```
