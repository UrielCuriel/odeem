"""Finds the stored documents that the current models cannot read."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from odeem import Model, OdeemContext, metadata
from odeem.codec import decode, unknown_paths
from odeem.context import Document, operation
from odeem.errors import UnknownKindError
from odeem.meta import model_of
from pydantic import ValidationError
from pymongo.asynchronous.command_cursor import AsyncCommandCursor
from pymongo.asynchronous.cursor import AsyncCursor

from .errors import safe_path
from .models import by_collection, field_names


@dataclass(frozen=True, slots=True)
class CollectionCheck:
    """How the documents of a collection fit its model."""

    collection: str
    documents: int
    """How many were read."""
    unreadable: int
    """How many the model rejects."""
    problems: Mapping[tuple[str, str], int]
    """Documents by path and kind of error, such as `("price", "missing")`.

    `*` is a list item, or a key of a dictionary."""
    unknown: Mapping[str, int]
    """Documents by path that the model does not declare. They can be read."""


async def check_documents(
    models: Iterable[type[Model]], *, sample: int | None = None, using: OdeemContext | None = None
) -> tuple[CollectionCheck, ...]:
    """Validate what is stored with the current models, to know what a migration must fix.

    It reads every document, or `sample` random ones for each collection. It never writes, and the
    result has no stored values.
    """
    found = []
    async with operation(using) as scope:
        for name, candidates in by_collection(models).items():
            collection = scope.collection(name)
            cursor: AsyncCursor[Document] | AsyncCommandCursor[Document]
            if sample is None:
                cursor = collection.find(session=scope.session)
            else:
                cursor = await collection.aggregate(
                    [{"$sample": {"size": sample}}], session=scope.session
                )
            root = candidates[0].__odeem_root__ if candidates else None
            kind = metadata(root).kind_field if root else None
            kind_name = kind.name if kind else ""
            documents = unreadable = 0
            problems: Counter[tuple[str, str]] = Counter()
            unknown: Counter[str] = Counter()
            async with cursor:
                async for document in cursor:
                    documents += 1
                    errors: dict[tuple[str, str], None] = {}
                    try:
                        # With `Kind()` the document says which model it is of.
                        fitting = [model_of(root, document)] if root else candidates
                    except UnknownKindError:
                        fitting = []
                        errors[kind_name, "unknown_kind"] = None
                    for model in fitting:
                        try:
                            model.model_validate(
                                decode(model, document), by_alias=False, by_name=True
                            )
                        except ValidationError as error:
                            errors = errors or {
                                (safe_path(e["loc"], field_names(model)), e["type"]): None
                                for e in error.errors(include_input=False, include_context=False)
                            }
                        else:
                            unknown.update(set(unknown_paths(model, document)))
                            break
                    else:
                        unreadable += 1
                        problems.update(errors.keys())
            found.append(CollectionCheck(name, documents, unreadable, problems, unknown))
    return tuple(found)
