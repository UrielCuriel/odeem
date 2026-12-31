"""Indicative measurement: cost of each layer over PyMongo on the same machine.

Not a benchmark: a single process, a local server, small documents.
Usage: python performance.py LIBRARY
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
except ImportError:  # the MongoEngine environment does not have it
    BaseModel = object  # type: ignore
from pymongo import AsyncMongoClient, MongoClient  # noqa: E402

URI = "mongodb://127.0.0.1:27117/?replicaSet=rs0"
N, REPS = 5000, 7
library = sys.argv[1]
base = MongoClient(URI)["r0_perf"]
base.notes.drop()
base.notes.insert_many([
    {"title": f"n{i}", "body": "x" * 200, "rating": i, "meta": {"source": "web", "tags": ["a", "b"]}}
    for i in range(N)])


async def measure() -> list[float]:
    if library in ("beanie2", "beanie3"):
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
        read = lambda: Note.find_all().to_list()  # noqa: E731
    elif library == "odmantic":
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

        async def read() -> list:
            return await motor.find(NoteO)
    else:
        col = AsyncMongoClient(URI)["r0_perf"].notes
        if library == "pymongo":
            read = lambda: col.find().to_list()  # noqa: E731
        else:
            class MetaP(BaseModel):
                source: str
                tags: list[str]

            class NoteP(BaseModel):
                title: str
                body: str
                rating: int
                meta: MetaP

            async def read() -> list:
                return [NoteP.model_validate(d) async for d in col.find()]
    times = []
    for _ in range(REPS + 1):
        t = time.perf_counter()
        assert len(await read()) == N
        times.append(time.perf_counter() - t)
    return times[1:]


def measure_mongoengine() -> list[float]:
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
    times = []
    for _ in range(REPS + 1):
        t = time.perf_counter()
        assert len(list(NoteM.objects)) == N
        times.append(time.perf_counter() - t)
    return times[1:]


t = measure_mongoengine() if library == "mongoengine" else asyncio.run(measure())
r = {"library": library, "operation": f"read {N} documents", "repetitions": REPS,
     "python": sys.version.split()[0], "median_ms": round(statistics.median(t) * 1000, 1),
     "min_ms": round(min(t) * 1000, 1), "max_ms": round(max(t) * 1000, 1)}
print(json.dumps(r, ensure_ascii=False))
with (Path(__file__).parent.parent / "results" / "performance.jsonl").open("a") as f:
    f.write(json.dumps(r, ensure_ascii=False) + "\n")
