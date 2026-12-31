"""Creates the declared indexes that an inspection found missing."""

from __future__ import annotations

from odeem import IndexPlan, OdeemContext
from odeem.context import operation
from odeem.errors import TransactionError
from pymongo.errors import DuplicateKeyError

from .errors import DuplicateValuesError, IndexConflictError
from .steps import durable


async def create_indexes(plan: IndexPlan, *, using: OdeemContext | None = None) -> tuple[str, ...]:
    """Create the missing indexes of a plan from `Model.inspect_indexes()` and return their names.

    It never changes or removes an index. If one differs from its declaration, it fails before
    creating any. MongoDB keeps serving reads and writes during most of the build.
    """
    wrong = [c.declared.name for c in (*plan.different, *plan.conflicts) if c.declared is not None]
    if wrong:
        raise IndexConflictError(
            f"{plan.collection}: another index prevents creating {', '.join(wrong)}. Declare it "
            "with another name, or remove the old one with DropIndex"
        )
    missing = [check.declared for check in plan.missing if check.declared is not None]
    if not missing:
        return ()
    async with operation(using) as scope:
        if scope.session is not None:
            raise TransactionError("Indexes cannot be created inside a transaction")
        try:
            # Together, so that the collection is read once.
            await durable(scope, plan.collection).create_indexes([s.to_pymongo() for s in missing])
        except DuplicateKeyError as error:
            fields = ", ".join((error.details or {}).get("keyPattern", {})) or "a unique index"
            # Without the cause, whose message has the repeated value.
            raise DuplicateValuesError(
                f"{plan.collection}: documents repeat the value of {fields}; none was created"
            ) from None
    return tuple(spec.name for spec in missing)
