from collections.abc import AsyncIterator

import pytest
from databases import db, standalone
from kinds import create_indexes, strict
from odeem import OdeemContext

__all__ = ["db", "standalone"]


@pytest.fixture
async def queue(db: OdeemContext) -> AsyncIterator[OdeemContext]:
    """A database with the indexes, whose client has what a worker asks for."""
    async with strict(db) as context:
        await create_indexes(context)
        yield context
