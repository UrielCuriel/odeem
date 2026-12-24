"""Medición orientativa: coste de cada capa sobre PyMongo en la misma máquina.

No es un benchmark: un solo proceso, servidor local, documentos pequeños.
Uso: python rendimiento.py BIBLIOTECA
"""

import asyncio
import json
import statistics
import sys
import time
import warnings
from pathlib import Path

warnings.simplefilter("ignore")
try:
    from pydantic import BaseModel
except ImportError:  # el entorno de MongoEngine no lo trae
    BaseModel = object  # type: ignore
from pymongo import AsyncMongoClient, MongoClient  # noqa: E402

URI = "mongodb://127.0.0.1:27117/?replicaSet=rs0"
N, REPS = 5000, 7
cual = sys.argv[1]
base = MongoClient(URI)["r0_perf"]
base.notes.drop()
base.notes.insert_many([
    {"title": f"n{i}", "body": "x" * 200, "rating": i, "meta": {"source": "web", "tags": ["a", "b"]}}
    for i in range(N)])


async def medir() -> list[float]:
    if cual in ("beanie2", "beanie3"):
        from beanie import Document, init_beanie

        class Meta(BaseModel):
            source: str
            tags: list[str]

        class Note(Document):
            title: str
            body: str
            rating: int
            meta: Meta

            class Settings:
                name = "notes"

        await init_beanie(database=AsyncMongoClient(URI)["r0_perf"], document_models=[Note])
        leer = lambda: Note.find_all().to_list()  # noqa: E731
    elif cual == "odmantic":
        from motor.motor_asyncio import AsyncIOMotorClient
        from odmantic import AIOEngine, EmbeddedModel, Model

        class MetaO(EmbeddedModel):
            source: str
            tags: list[str]

        class NoteO(Model):
            title: str
            body: str
            rating: int
            meta: MetaO
            model_config = {"collection": "notes"}

        motor = AIOEngine(client=AsyncIOMotorClient(URI), database="r0_perf")

        async def leer() -> list:
            return await motor.find(NoteO)
    else:
        col = AsyncMongoClient(URI)["r0_perf"].notes
        if cual == "pymongo":
            leer = lambda: col.find().to_list()  # noqa: E731
        else:
            class MetaP(BaseModel):
                source: str
                tags: list[str]

            class NoteP(BaseModel):
                title: str
                body: str
                rating: int
                meta: MetaP

            async def leer() -> list:
                return [NoteP.model_validate(d) async for d in col.find()]
    tiempos = []
    for _ in range(REPS + 1):
        t = time.perf_counter()
        assert len(await leer()) == N
        tiempos.append(time.perf_counter() - t)
    return tiempos[1:]


def medir_mongoengine() -> list[float]:
    import mongoengine as me

    class MetaM(me.EmbeddedDocument):
        source = me.StringField()
        tags = me.ListField(me.StringField())

    class NoteM(me.Document):
        title = me.StringField()
        body = me.StringField()
        rating = me.IntField()
        info = me.EmbeddedDocumentField(MetaM, db_field="meta")
        meta = {"collection": "notes"}

    me.connect("r0_perf", host=URI)
    tiempos = []
    for _ in range(REPS + 1):
        t = time.perf_counter()
        assert len(list(NoteM.objects)) == N
        tiempos.append(time.perf_counter() - t)
    return tiempos[1:]


t = medir_mongoengine() if cual == "mongoengine" else asyncio.run(medir())
r = {"biblioteca": cual, "operacion": f"leer {N} documentos", "repeticiones": REPS,
     "python": sys.version.split()[0], "mediana_ms": round(statistics.median(t) * 1000, 1),
     "min_ms": round(min(t) * 1000, 1), "max_ms": round(max(t) * 1000, 1)}
print(json.dumps(r, ensure_ascii=False))
with (Path(__file__).parent.parent / "resultados" / "rendimiento.jsonl").open("a") as f:
    f.write(json.dumps(r, ensure_ascii=False) + "\n")
