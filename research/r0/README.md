# R0: tests of the alternatives

Original code that runs cases R01 to R14 of [RESEARCH.md](../../docs/RESEARCH.md) on existing ODMs. The results are
interpreted in [R0-COMPARISON.md](../../docs/research/R0-COMPARISON.md).

| Path | Contents |
| --- | --- |
| `cases/*_cases.py` | One script per library. Beanie 2 and 3 share `beanie_cases.py` |
| `cases/common.py` | Registry of cases and capture of the commands that the driver sends |
| `cases/performance.py` | Reading 5000 documents, indicative |
| `typing_checks/*_t.py` | Fixtures with `# Tn ok` and `# Tn error` marks |
| `typing_checks/check.py` | Runs Pyright, mypy and ty and compares with the marks |
| `results/*.json` | Output of the scripts, translated as explained below |

The scripts and their results were written in Spanish and translated on 2026-12-29, without running them again. Keys,
descriptions, sample strings and the error messages of Odeem P0, which were in Spanish at that commit, are translated.
Every other value is the original output.

## Reproducing

This needs a MongoDB replica set (port 27117) and a standalone one (27118). The scripts drop the databases whose name
starts with `r0_`; do not point them at a server with data. `R0_RS_URI` and `R0_SOLO_URI` change the addresses.

```bash
mongod --replSet rs0 --port 27117 --dbpath /tmp/rs --bind_ip 127.0.0.1 --fork --logpath /tmp/rs.log
mongod --port 27118 --dbpath /tmp/solo --bind_ip 127.0.0.1 --fork --logpath /tmp/solo.log
mongosh --port 27117 --eval 'rs.initiate({_id:"rs0",members:[{_id:0,host:"127.0.0.1:27117"}]})'

# One environment per library
uv venv -p 3.13 .venv-beanie2 && VIRTUAL_ENV=.venv-beanie2 uv pip install beanie==2.2.1 fastapi "httpx<1" pyright mypy ty
.venv-beanie2/bin/python -W ignore cases/beanie_cases.py
.venv-beanie2/bin/python typing_checks/check.py typing_checks/beanie_t.py beanie2
```

| Environment | Python | Packages |
| --- | --- | --- |
| Beanie 2 | 3.13 | `beanie==2.2.1` |
| Beanie 3 | 3.14 | `beanie==3.0.0b2` (with `--prerelease allow`) |
| ODMantic | 3.14 | `odmantic==1.1.0` |
| MongoEngine | 3.14 | `mongoengine==0.29.3` |
| LightODM | 3.14 | `lightodm==0.2.0` |
| Mongoz | 3.14 | `mongoz==0.15.0` |
| PyMongo + Pydantic | 3.14 | `pymongo==4.20.3 pydantic==2.14.4` |
| Odeem P0 | 3.14 | `packages/odeem` of PR 1, commit `06b987f` |

Beanie 3 is distributed under the BUSL-1.1 license, which allows testing and evaluation. Only its public API is used
here, and none of its code is copied.
