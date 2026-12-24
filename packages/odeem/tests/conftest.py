"""MongoDB real. Sin las variables, las pruebas de integración se omiten.

ODEEM_MONGO_RS: replica set (admite transacciones). ODEEM_MONGO_STANDALONE: servidor suelto.
"""

import os
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from odeem import Context
from pymongo import AsyncMongoClient


async def _database(variable: str) -> AsyncIterator[Context]:
    url = os.environ.get(variable)
    if not url:
        pytest.skip(f"define {variable} para esta prueba")
    client: AsyncMongoClient = AsyncMongoClient(url, serverSelectionTimeoutMS=3000)
    name = f"odeem_test_{uuid4().hex[:12]}"
    try:
        yield Context(client[name])
        await client.drop_database(name)
    finally:
        await client.close()


@pytest.fixture
async def db() -> AsyncIterator[Context]:
    async for context in _database("ODEEM_MONGO_RS"):
        yield context


@pytest.fixture
async def db_b() -> AsyncIterator[Context]:
    async for context in _database("ODEEM_MONGO_RS"):
        yield context


@pytest.fixture
async def standalone() -> AsyncIterator[Context]:
    async for context in _database("ODEEM_MONGO_STANDALONE"):
        yield context
