"""Odeem: the metadata-first MongoDB ODM for modern Python."""

from importlib.metadata import version as _version

from .aggregate import Group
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
    Kind,
    NotPersisted,
    Revision,
    UniqueIndex,
    UpdatedAt,
    count,
    default,
    default_factory,
)
from .indexes import Index, IndexCheck, IndexPlan, IndexSpec, declared_indexes
from .meta import FieldMeta, ModelMeta, Variants, metadata
from .model import Embedded, Model
from .pages import Page
from .refs import Ref, load_refs
from .save import save_command

__version__ = _version("odeem")

__all__ = [
    "__version__",
    "Attr", "BsonName", "Contract", "ContractFieldMeta", "ContractMeta", "CreatedAt",
    "Embedded", "FieldMeta", "FieldRef", "Generated", "Group", "Id", "Index", "IndexCheck",
    "IndexPlan", "IndexSpec", "Internal", "Kind", "Model", "ModelMeta", "NotPersisted",
    "OdeemContext", "Page", "Ref", "Revision", "UniqueIndex", "UpdatedAt", "Variants",
    "contract_metadata", "count", "declared_indexes", "default", "default_factory", "load_refs",
    "materialize", "metadata", "omitted", "save_command", "transaction",
]  # fmt: skip
