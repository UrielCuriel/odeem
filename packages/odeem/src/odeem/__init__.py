"""Odeem: the metadata-first MongoDB ODM for modern Python."""

from importlib.metadata import version as _version

from .context import OdeemContext, transaction
from .contracts import (
    Contract,
    ContractFieldMeta,
    ContractMeta,
    contract_metadata,
    materialize,
    omitted,
)
from .fields import (
    Attr,
    BsonName,
    CreatedAt,
    FieldRef,
    Generated,
    Id,
    Internal,
    NotPersisted,
    Revision,
    UniqueIndex,
    UpdatedAt,
    default,
    default_factory,
)
from .meta import FieldMeta, ModelMeta, metadata
from .model import Embedded, Model
from .save import save_command

__version__ = _version("odeem")

__all__ = [
    "__version__",
    "Attr", "BsonName", "Contract", "ContractFieldMeta", "ContractMeta", "CreatedAt",
    "Embedded", "FieldMeta", "FieldRef", "Generated", "Id", "Internal", "Model", "ModelMeta",
    "NotPersisted", "OdeemContext", "Revision", "UniqueIndex", "UpdatedAt", "contract_metadata",
    "default", "default_factory", "materialize", "metadata", "omitted", "save_command",
    "transaction",
]  # fmt: skip
