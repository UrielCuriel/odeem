"""Checks that the declared indexes are there. It never creates them."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from contextvars import Context
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from odeem import OdeemContext
from pymongo import ReadPreference
from pymongo.errors import OperationFailure

from .errors import TaskIndexError

if TYPE_CHECKING:
    from pymongo import AsyncMongoClient

_verified: WeakKeyDictionary[AsyncMongoClient[Any], set[str]] = WeakKeyDictionary()
"""Databases whose index of keys was seen by this process."""


async def require_key_index(context: OdeemContext) -> None:
    database = context.database
    if database.name in _verified.get(database.client, ()):
        return
    # MongoDB cannot list indexes in a transaction, so this leaves the active one aside.
    await asyncio.create_task(
        check_indexes(OdeemContext(database), {"active_key"}), context=Context()
    )
    _verified.setdefault(database.client, set()).add(database.name)


async def check_indexes(context: OdeemContext, names: Collection[str] | None = None) -> None:
    """Fail unless the declared indexes, or those in `names`, exist as declared and are built."""
    from .tasks import TaskRecord

    plan = await TaskRecord.inspect_indexes(using=context)
    collection = context.database.get_collection(
        plan.collection, read_preference=ReadPreference.PRIMARY
    )
    wrong: list[str] = []
    for check in plan.checks:
        if check.declared is None or (names is not None and check.declared.name not in names):
            continue
        name = check.declared.name
        if check.state != "equivalent" or check.unverified:
            state = check.state if check.state != "equivalent" else "not verifiable"
            wrong.append(f"{name} ({state})")
            continue
        assert check.stored is not None
        try:
            # MongoDB lists an index while it builds it, but does not accept it as a hint.
            await collection.find_one({}, {"_id": 1}, hint=check.stored["name"])
        except OperationFailure as error:
            if error.code != 2:
                raise
            wrong.append(f"{name} (not built yet)")
    if wrong:
        raise TaskIndexError(
            f"{plan.collection}: {', '.join(wrong)}. Create the indexes that TaskRecord declares"
        )
