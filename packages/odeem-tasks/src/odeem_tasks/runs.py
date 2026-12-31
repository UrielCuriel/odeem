"""What a worker writes in the queue. Everything but taking requires the token of the run."""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pymongo
from bson import ObjectId
from odeem import OdeemContext
from odeem.context import Document, Scope, operation
from pymongo import ReturnDocument

from .tasks import ACTIVE, durable

WORKER_LOST = "WorkerLost"
"""`error` of a task whose last worker neither finished it nor said why."""


@dataclass(frozen=True, slots=True)
class Taken:
    documents: list[Document]
    seen: int
    """Tasks that could be taken: with some, there may be more."""


def _milliseconds(value: timedelta) -> int:
    return round(value.total_seconds() * 1000)


def _later(value: timedelta) -> Document:
    # The clock of the server, so that those of the workers do not matter.
    return {"$add": ["$$NOW", _milliseconds(value)]}


class Queue:
    def __init__(self, context: OdeemContext, lease: timedelta) -> None:
        self.context = context
        self.lease = lease

    async def take(self, attempts: Mapping[str, int], count: int, limit: float) -> Taken:
        """Take up to `count` tasks of the kinds in `attempts`, which has the limit of each."""
        token = secrets.token_hex(12)
        ready: Document = {
            "kind": {"$in": list(attempts)},
            "due": ACTIVE,
            "$expr": {"$lte": ["$due", "$$NOW"]},
        }
        branches = [
            {"case": {"$eq": ["$kind", {"$literal": kind}]}, "then": most}
            for kind, most in attempts.items()
        ]
        spent = {"$gte": ["$attempt", {"$switch": {"branches": branches, "default": 0}}]}

        def unless_spent(value: Any, otherwise: Any = "$$REMOVE") -> Document:
            return {"$cond": [spent, otherwise, value]}

        change: list[Document] = [
            {
                "$set": {
                    "due": unless_spent(_later(self.lease)),
                    "token": unless_spent(token),
                    "attempt": unless_spent({"$add": ["$attempt", 1]}, "$attempt"),
                    "failed": unless_spent("$$REMOVE", "$$NOW"),
                    "error": unless_spent("$error", WORKER_LOST),
                }
            }
        ]
        async with self.context.scope(), operation(None) as scope:
            with pymongo.timeout(limit):
                queue = durable(scope)
                if count == 1:
                    document = await queue.find_one_and_update(
                        ready, change, sort=[("due", 1)], return_document=ReturnDocument.AFTER
                    )
                    if document is None:
                        return Taken([], 0)
                    return Taken([document] if document.get("token") == token else [], 1)
                candidates = queue.find(ready, {"_id": 1}, sort=[("due", 1)], limit=count)
                order = [d["_id"] for d in await candidates.to_list()]
                if not order:
                    return Taken([], 0)
                result = await queue.update_many({"_id": {"$in": order}, **ready}, change)
                if not result.modified_count:
                    return Taken([], len(order))
                # MongoDB does not say which ones it changed.
                won = await queue.find({"_id": {"$in": order}, "token": token}).to_list()
        won.sort(key=lambda d: order.index(d["_id"]))
        return Taken(won, len(order))

    async def _update(self, id: ObjectId, token: str, change: list[Document], limit: float) -> bool:
        async with self.context.scope(), operation(None) as scope:
            with pymongo.timeout(limit):
                result = await durable(scope).update_one({"_id": id, "token": token}, change)
        return result.matched_count == 1

    async def renew(self, id: ObjectId, token: str, limit: float) -> bool:
        return await self._update(id, token, [{"$set": {"due": _later(self.lease)}}], limit)

    async def put_back(
        self, id: ObjectId, token: str, error: str, wait: timedelta, limit: float
    ) -> bool:
        """Leave the task for another attempt."""
        change: list[Document] = [
            {"$set": {"due": _later(wait), "error": {"$literal": error}}},
            {"$unset": "token"},
        ]
        return await self._update(id, token, change, limit)

    async def fail(self, id: ObjectId, token: str, error: str, limit: float) -> bool:
        change: list[Document] = [
            {"$set": {"failed": "$$NOW", "error": {"$literal": error}}},
            {"$unset": ["token", "due"]},
        ]
        return await self._update(id, token, change, limit)

    async def finish(self, id: ObjectId, token: str, keep: timedelta | None, limit: float) -> bool:
        async with self.context.scope(), operation(None) as scope:
            with pymongo.timeout(limit):
                return await finish_in(scope, id, token, keep)


async def finish_in(scope: Scope, id: ObjectId, token: str, keep: timedelta | None) -> bool:
    """Finish the task in `scope`, which may be a transaction."""
    mine = {"_id": id, "token": token}
    queue = durable(scope)
    if keep is None:
        return (await queue.delete_one(mine, session=scope.session)).deleted_count == 1
    change: list[Document] = [
        {"$set": {"expires": _later(keep)}},
        {"$unset": ["token", "due", "error"]},
    ]
    return (await queue.update_one(mine, change, session=scope.session)).matched_count == 1
