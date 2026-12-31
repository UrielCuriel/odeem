"""The environment of a database, such as `dev`, recorded in the database itself.

It prevents mistakes, such as adding examples to production. It is not a permission: whoever can
write in the database can change it.
"""

from __future__ import annotations

import re

from odeem import OdeemContext
from odeem.context import Scope
from pymongo.errors import DuplicateKeyError

from .errors import EnvironmentMismatchError
from .runner import outside_transaction
from .steps import ENVIRONMENT, durable

_ID = "environment"
_NAME = re.compile(r"[a-z0-9_-]+")


def is_name(name: object) -> bool:
    """Tell whether it can be an environment. `Dev` or `dev ` would look like another one."""
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


async def get_environment(*, using: OdeemContext | None = None) -> str | None:
    """Return the environment recorded in the database, or `None`. Only reads."""
    async with outside_transaction(using) as scope:
        return await read_environment(scope)


async def set_environment(
    name: str, *, replace: str | None = None, using: OdeemContext | None = None
) -> None:
    """Record which environment the database is, once. `seed()` reads it.

    To change it, `replace` has the current one; it fails if it is another by now. A `seed()` that
    is already running goes on with the one that it read.
    """
    if not is_name(name):
        raise EnvironmentMismatchError(
            "The name of an environment only has a-z, 0-9, `_` and `-`, such as dev"
        )
    async with outside_transaction(using) as scope:
        collection = durable(scope, ENVIRONMENT)
        current = await read_environment(scope)
        if replace is not None:
            result = await collection.update_one(
                {"_id": _ID, "name": {"$eq": replace}}, {"$set": {"name": name}}
            )
            if not result.matched_count:
                raise EnvironmentMismatchError(
                    f"This database is not {replace!r}, so its environment was not changed"
                )
            return
        if current is None:
            try:
                await collection.insert_one({"_id": _ID, "name": name})
            except DuplicateKeyError:  # Another process recorded it meanwhile.
                current = await read_environment(scope)
            else:
                return
        if current != name:
            raise EnvironmentMismatchError(
                f"This database is already {current!r}. To change it, say which one it replaces"
            )


async def read_environment(scope: Scope) -> str | None:
    async with durable(scope, ENVIRONMENT).find().limit(2) as cursor:
        found = await cursor.to_list()
    if not found:
        return None
    if len(found) > 1 or found[0].keys() != {"_id", "name"} or found[0]["_id"] != _ID:
        problem = "something that is not its record"
    elif not is_name(found[0]["name"]):
        problem = "an invalid name"
    else:
        name: str = found[0]["name"]
        return name
    raise EnvironmentMismatchError(
        f"The collection {ENVIRONMENT!r} has {problem}, so this database could be any "
        "environment; empty it and record it again"
    )
