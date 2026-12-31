# Performance of Odeem 0.1.0a2

- **Date:** 2026-12-28
- **Code measured:** `odeem==0.1.0a2`, installed from PyPI
- **Complete tables:** [`benchmarks/results/README.md`](../../benchmarks/results/README.md), generated from the data
- **Previous measurement:** [P3-PERFORMANCE.md](P3-PERFORMANCE.md), before the read and write improvements

## Result

The reference is PyMongo with a hand-written Pydantic model. Over it, Odeem spends between 1.1 and 1.7 times the CPU, depending on the operation.

| Client CPU | Odeem | Beanie 2.4.0 | Beanie with state |
| --- | --- | --- | --- |
| Read one by id | 1.20x | 1.25x | 1.40x |
| Read 1000 small documents | 1.53x | 2.31x | 7.38x |
| Read 100 documents with 50 embedded | 1.45x | 1.16x | 5.05x |
| Read 2 fields of 1000 documents | 1.73x | 2.30x | — |
| Validate and insert one | 1.10x | 1.61x | — |
| Change a field without reading (over PyMongo) | 1.23x | 1.29x | — |
| Read, change a field and save | 1.27x | — | 1.69x |
| Read a page of 20 after 5000 documents | 1.34x | 1.83x | — |
| Read 100 documents and the 50 they reference | 1.52x | 2.28x | — |
| Read 50 documents by id at once | 1.25x | 1.37x | 1.63x |

Reading one by id, changing a field and reading 50 at once give almost the same in Odeem and Beanie: the difference fits in the variation between runs.

## Where Odeem loses

- **Many embedded models:** Beanie without state spends less (1.16 against 1.45). Odeem translates names and types in each embedded model.
- **Memory:** an entity read with Odeem takes more than in the other variants: 3.3 kB per small document, against 2.2 kB with Pydantic and 3.1 kB with Beanie with state. For the large document they are 46.5, 29.5 and 39.6 kB. Odeem keeps the original document so that `save()` knows what changed. Reading with a contract (`select()`) does not keep it.
- **Reading few fields:** it is the highest proportion, 1.73.

## What is compared in the new cases

- **Page:** 10,000 documents with an index on the order. PyMongo and Pydantic use a hand-written cursor. Beanie offers no cursors, so it uses `skip()` and `limit()`, whose cost on the server grows with the position: 4.2 ms in total against Odeem's 2.1.
- **References:** PyMongo, Pydantic and Odeem (`load_refs()`) make two queries. Beanie uses `Link` with `fetch_links=True`, which resolves it on the server with `$lookup`.
- **Concurrency:** 50 reads with `asyncio.gather` in one process. It measures the cost in a single thread, not how far the server scales.
- **Memory:** bytes per document that stay in use while the application keeps the result, measured with `tracemalloc`.

## How it was measured

The method is that of the [previous measurement](P3-PERFORMANCE.md#how-it-was-measured): same process, same data, turns in random order, and a prior check that all the variants return and store the same. There are three runs of 25 rounds.

There is one change, decided on seeing the data. The machine alternated between two speeds, and the median fell on one or the other depending on the run: for the same operation, Odeem's proportion went from 1.13 to 1.51. CPU is now summarized with the 10th percentile of each run, which barely changes between them (from 1.46 to 1.54 in that case). In list reads this change does not favor Odeem: the median gave lower proportions, 1.45 and 1.35. The data of each run has both figures.

- **Environment:** Python 3.14.6, Pydantic 2.14.4, PyMongo 4.20.3, MongoDB 8.3.18 in Docker as a single-node replica set, Linux, 4 Intel Xeon CPUs at 2.8 GHz in a virtual machine. It is a different machine from that of 25 December: compare the proportions, not the times.
- **Not measured:** bulk writes, transactions, several processes and a remote server.

## Data format

`benchmarks/results/latest.json` is what other programs should read. `format` changes only if a reader has to adapt.

| Key | Content |
| --- | --- |
| `format`, `date`, `runs`, `environment` | Format version, date, number of runs, and versions and machine |
| `variants[]` | A stable `id` and a `label` to show, in order |
| `scenarios[]` | A stable `id`, `title`, `documents` per operation, `reference` (`id` of the variant it is compared with) and `variants` |
| `scenarios[].variants.<id>` | `cpu_us`, `cpu_ratio` over the reference, `wall_us` (p50) and `wall_p95_us` |
| `memory_per_document[]` | Like `scenarios[]`, with `kept_bytes` and `peak_bytes` |

Each figure is `{median, low, high}` across the runs. Times are µs per operation, not per document. A variant that does not apply to a case does not appear in it, and cases and variants may be added without changing `format`.

## Repeating it

With MongoDB running as in [CONTRIBUTING.md](../../CONTRIBUTING.md). Each run takes about two minutes, and they must go one after another:

```bash
for n in 1 2 3; do
  uv run --no-project --python 3.14 --with odeem==0.1.0a2 --with beanie==2.4.0 \
    python benchmarks/run.py --rounds 25 --seed $n --json benchmarks/results/odeem-0.1.0a2/run-$n.json
done
python benchmarks/summarize.py benchmarks/results/odeem-0.1.0a2/run-*.json \
  --json benchmarks/results/latest.json --markdown benchmarks/results/README.md
```
