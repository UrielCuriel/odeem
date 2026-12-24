"""Odeem: ODM metadata-first para MongoDB. Prototipo de viabilidad (P0), no publicable."""

from .context import Context, transaction
from .contracts import Contract, materialize, omitted
from .fields import (
    Attr,
    BsonName,
    CreatedAt,
    FieldRef,
    Generated,
    Id,
    Internal,
    NotPersisted,
    UniqueIndex,
    UpdatedAt,
    default,
    default_factory,
)
from .meta import FieldMeta, ModelMeta, metadata
from .model import Embedded, Model

__all__ = [
    "Attr", "BsonName", "Context", "Contract", "CreatedAt", "Embedded", "FieldMeta", "FieldRef",
    "Generated", "Id", "Internal", "Model", "ModelMeta", "NotPersisted", "UniqueIndex",
    "UpdatedAt", "default", "default_factory", "materialize", "metadata", "omitted", "transaction",
]  # fmt: skip
