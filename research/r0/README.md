# R0: pruebas de alternativas

Código original que ejecuta los casos R01 a R14 de [RESEARCH.md](../../docs/RESEARCH.md) sobre ODMs existentes. Los resultados se interpretan en [R0-COMPARATIVA.md](../../docs/research/R0-COMPARATIVA.md).

| Ruta | Contenido |
| --- | --- |
| `casos/*_casos.py` | Un script por biblioteca. Beanie 2 y 3 comparten `beanie_casos.py` |
| `casos/comun.py` | Registro de casos y captura de los comandos que el driver envía |
| `casos/rendimiento.py` | Lectura de 5000 documentos, orientativa |
| `tipado/*_t.py` | Fixtures con marcas `# Tn ok` y `# Tn error` |
| `tipado/verificar.py` | Ejecuta Pyright, mypy y ty y compara con las marcas |
| `resultados/*.json` | Salida sin editar |

## Reproducir

Hacen falta un MongoDB en replica set (puerto 27117) y otro standalone (27118). Los scripts borran las bases cuyo nombre empieza por `r0_`; no los apuntes a un servidor con datos. `R0_RS_URI` y `R0_SOLO_URI` cambian las direcciones.

```bash
mongod --replSet rs0 --port 27117 --dbpath /tmp/rs --bind_ip 127.0.0.1 --fork --logpath /tmp/rs.log
mongod --port 27118 --dbpath /tmp/solo --bind_ip 127.0.0.1 --fork --logpath /tmp/solo.log
mongosh --port 27117 --eval 'rs.initiate({_id:"rs0",members:[{_id:0,host:"127.0.0.1:27117"}]})'

# Un entorno por biblioteca
uv venv -p 3.13 .venv-beanie2 && VIRTUAL_ENV=.venv-beanie2 uv pip install beanie==2.2.1 fastapi "httpx<1" pyright mypy ty
.venv-beanie2/bin/python -W ignore casos/beanie_casos.py
.venv-beanie2/bin/python tipado/verificar.py tipado/beanie_t.py beanie2
```

| Entorno | Python | Paquetes |
| --- | --- | --- |
| Beanie 2 | 3.13 | `beanie==2.2.1` |
| Beanie 3 | 3.14 | `beanie==3.0.0b2` (con `--prerelease allow`) |
| ODMantic | 3.14 | `odmantic==1.1.0` |
| MongoEngine | 3.14 | `mongoengine==0.29.3` |
| LightODM | 3.14 | `lightodm==0.2.0` |
| Mongoz | 3.14 | `mongoz==0.15.0` |
| PyMongo + Pydantic | 3.14 | `pymongo==4.20.3 pydantic==2.14.4` |
| Odeem P0 | 3.14 | `packages/odeem` del PR 1, commit `06b987f` |

Beanie 3 se distribuye con licencia BUSL-1.1, que permite pruebas y evaluación. Aquí sólo se usa su API pública y no se copia código suyo.
