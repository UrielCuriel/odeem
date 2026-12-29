"""Coste de odeem-migrations frente a hacer lo mismo con PyMongo, sin sus comprobaciones.

ODEEM_MONGO_RS=... uv run --all-packages benchmarks/migrations.py [documentos]
"""

import asyncio
import os
import sys
import time
from collections.abc import Awaitable, Callable
from statistics import median
from typing import Any

from odeem import Attr, Model, OdeemContext
from odeem_migrations import Migration, Transform, Update, check_documents, migrate
from pymongo import AsyncMongoClient, UpdateOne, WriteConcern

COUNT = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
ROUNDS = 3
PENDING = {"price_cents": {"$exists": False}}
CENTS = {"price_cents": {"$multiply": ["$price", 100]}}


class Product(Model, collection="products"):
    id: Attr[int]
    price: Attr[int]
    text: Attr[str]
    price_cents: Attr[int]


def to_cents(document: dict[str, Any]) -> dict[str, Any]:
    return {"price_cents": document["price"] * 100}


async def main() -> None:
    async with AsyncMongoClient(os.environ["ODEEM_MONGO_RS"]) as client:
        database = client["odeem_bench_migrations"]
        db = OdeemContext(database)
        source = database["source"]
        products = database.get_collection("products", write_concern=WriteConcern("majority"))
        await client.drop_database(database.name)
        for start in range(0, COUNT, 10_000):
            await source.insert_many(
                {"_id": i, "price": i, "text": "x" * 900} for i in range(start, start + 10_000)
            )

        async def raw_update() -> None:
            await products.update_many(PENDING, [{"$set": CENTS}])

        async def raw_loop() -> None:
            async with products.find(PENDING, {"price": 1}, batch_size=1000) as cursor:
                while documents := await cursor.to_list(1000):
                    await products.bulk_write(
                        [UpdateOne({"_id": d["_id"]}, {"$set": to_cents(d)}) for d in documents],
                        ordered=False,
                    )

        update = [Migration("update", Update("products", PENDING, CENTS))]
        transform = [
            Migration(
                "transform", Transform("products", PENDING, ["price", "price_cents"], to_cents)
            )
        ]
        cases: dict[str, Callable[[], Awaitable[object]]] = {
            "update_many": raw_update,
            "Update": lambda: migrate(update, using=db),
            "find + bulk_write": raw_loop,
            "Transform": lambda: migrate(transform, using=db),
        }
        times: dict[str, list[float]] = {name: [] for name in cases}
        for _ in range(ROUNDS):
            for name, run in cases.items():
                await source.aggregate([{"$out": "products"}])
                await database["odeem_migrations"].drop()
                started = time.perf_counter()
                await run()
                times[name].append(time.perf_counter() - started)
                assert not await products.count_documents(PENDING)
        print(f"{COUNT} documentos de 1 KB, segundos (mediana, mínimo y máximo de {ROUNDS})")
        for name, found in times.items():
            print(f"{name:20} {median(found):6.2f} {min(found):6.2f} {max(found):6.2f}")

        started = time.perf_counter()
        await check_documents([Product], using=db)
        print(f"check_documents      {time.perf_counter() - started:6.2f}")
        idle = []
        for _ in range(200):
            started = time.perf_counter()
            await migrate(transform, using=db)
            idle.append(time.perf_counter() - started)
        print(f"sin nada pendiente   {median(idle) * 1000:6.2f} ms")
        await client.drop_database(database.name)


asyncio.run(main())
