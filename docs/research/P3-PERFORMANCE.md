# First performance benchmark

- **Date:** 2026-12-25
- **Code measured:** Odeem at `4f7d3a1` (P0 to P3, with `save()`)
- **Script:** [`benchmarks/run.py`](../../benchmarks/run.py) · **Data:** [`benchmarks/results/`](../../benchmarks/results/)

This report is the starting point. [PR 11](https://github.com/UrielCuriel/odeem/pull/11) reduced the read cost described here. The current figures are in [PERFORMANCE.md](PERFORMANCE.md).

## Result

Odeem costs little in single-document operations, and too much when reading lists, above all with embedded models.

- **One document:** between 1.2 and 1.5 times the CPU of the reference, the same as Beanie or less.
- **Reading 1000 small documents:** 2.8 times Pydantic, similar to Beanie (2.6).
- **Reading 100 documents with 50 embedded each:** 7.5 times Pydantic. Beanie costs 1.2, and 5.5 if it also keeps the state to detect changes, which is what Odeem always does.

The cost of that read is neither in Pydantic nor in the driver. Leaving the driver out, more than 90 % goes into two steps of Odeem's own: `decode`, which translates BSON names and types, and `remember`, which prepares what `save()` needs later. Both inspect the types again for each element.

## Comparison

Client CPU in µs per operation. It is the median of 30 rounds, and the range of that median over three runs is given. In parentheses, how many times the reference, which is PyMongo with a hand-written Pydantic model.

| Operation | PyMongo, dict | PyMongo + Pydantic | Odeem | Beanie 2.4.0 | Beanie with state |
| --- | --- | --- | --- | --- | --- |
| Read one by id | 240 to 269 | 247 to 313 | 370 to 407 (1.3 to 1.5) | 376 to 445 (1.3 to 1.5) | 411 to 477 (1.5 to 1.7) |
| Read 1000 small | 2329 to 2473 | 4615 to 4791 | 13,351 to 13,628 (2.8 to 2.9) | 11,957 to 12,485 (2.6) | 34,683 to 36,742 (7.5 to 7.7) |
| Read 100 with 50 embedded | 2162 to 2248 | 5173 to 5197 | 38,744 to 39,523 (7.5 to 7.6) | 6054 to 6237 (1.2) | 28,161 to 28,704 (5.4 to 5.5) |
| Read 2 fields of 1000 | 1057 to 1134 | 1968 to 2053 | 3445 to 3547 (1.7 to 1.8) | 4729 to 4832 (2.3 to 2.4) | — |
| Validate and insert one | 353 to 358 | 384 to 409 | 481 to 500 (1.2 to 1.3) | 630 to 652 (1.6) | — |
| Change a field without reading | 357 to 369 | — | 436 to 458 (1.2, over dict) | 433 to 458 (1.2, over dict) | — |
| Read, change and save | 735 to 747 | 759 to 769 | 1028 to 1063 (1.4) | — | 1253 to 1293 (1.7) |

Total time, with the server on the same machine: median and p95 in ms of the first run. With a remote server, the network adds the same to every column and the relative differences go down.

| Operation | PyMongo + Pydantic | Odeem | Beanie 2.4.0 | Beanie with state |
| --- | --- | --- | --- | --- |
| Read one by id | 0.36 / 0.72 | 0.53 / 0.85 | 0.54 / 0.86 | 0.59 / 0.95 |
| Read 1000 small | 5.5 / 6.0 | 14.2 / 14.8 | 13.0 / 14.1 | 35.7 / 38.8 |
| Read 100 with 50 embedded | 5.7 / 6.2 | 39.3 / 40.8 | 6.7 / 7.3 | 29.3 / 29.9 |
| Read 2 fields of 1000 | 2.8 / 3.1 | 4.3 / 4.6 | 5.5 / 5.9 | — |
| Validate and insert one | 0.99 / 1.70 | 1.10 / 1.75 | 1.28 / 1.89 | — |
| Change a field without reading | 1.12 / 2.17 (dict) | 1.18 / 2.22 | 1.18 / 2.17 | — |
| Read, change and save | 1.75 / 2.67 | 2.10 / 3.06 | — | 2.38 / 3.20 |

## Where Odeem's time goes

CPU in µs per document, without a connection. The large document has 50 embedded ones.

| Step | Small | Large |
| --- | --- | --- |
| Read: `decode` | 5.6 to 5.9 | 161 to 170 |
| Read: validate with Pydantic | 1.8 to 1.9 | 23 to 24 |
| Read: `remember` | 0.9 to 1.0 | 144 to 150 |
| *Read with Pydantic alone, as a reference* | *1.5* | *16 to 18* |
| Write: `encode` | 9.3 to 9.8 | 122 to 129 |
| *Write with `model_dump`, as a reference* | *1.7 to 1.9* | *10 to 11* |

Compiling a filter by id costs between 7 and 8 µs, and an update of one field about 12 µs: not a problem.

As a test, without touching Odeem's code, I memoized the type inspection (`_container` and `embedded_in`). On the large document, `decode` went down from 159 to 74 µs and `remember` from 139 to 51 µs, with the same decoded document. More than that is needed to get close to Pydantic: the next step would be to compute only once per model which fields need conversion, and skip the others.

## How it was measured

- **CPU, not only the clock.** CPU time is that of the client process, so it does not include MongoDB. It is the figure that compares the libraries.
- **Same conditions.** All the variants use the same process, client, documents and constraints, with a database each. In each round they take turns in random order, and the first round is discarded.
- **Same result.** Before measuring, the script checks that they all return and store the same, and stops if not.
- **Beanie with state** is `use_state_management`, which Beanie needs to send only what changed. It is measured separately because it is optional.
- **Environment:** Python 3.14.6, Pydantic 2.14.4, PyMongo 4.20.3, MongoDB 8.3.18 in Docker as a single-node replica set, Linux, 4 Intel Xeon CPUs at 2.1 GHz in a virtual machine.

## Limits

- A single virtual machine, with client and server sharing the CPU. The proportions repeat between runs; the absolute values will change on another machine.
- There is no concurrency, transactions or memory measurement.
- There are no bulk writes, which [DESIGN.md §14](../DESIGN.md) asks for: Odeem does not have `insert_many` yet.
- `PyMongo + Pydantic` saves the field that the code knows has changed, without validating or detecting it. Odeem does both.
- It does not work as a check in CI: shared machines vary too much to fail on a small threshold.

## Repeating it

With MongoDB running and `ODEEM_MONGO_RS` set as in [CONTRIBUTING.md](../../CONTRIBUTING.md); it takes about 50 seconds:

```bash
uv run --with beanie==2.4.0 python benchmarks/run.py --json result.json
uv run python benchmarks/run.py --offline  # only the steps without a connection
```
