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
from .filters import Filters, PagedFilters, filter_by, sort_by
from .indexes import Index, IndexCheck, IndexPlan, IndexSpec, declared_indexes
from .meta import FieldMeta, ModelMeta, metadata
from .model import Embedded, Model
from .pages import Page
from .refs import Ref, load_refs
from .save import save_command

__version__ = _version("odeem")

__all__ = [
    "__version__",
    "Attr", "BsonName", "Contract", "ContractFieldMeta", "ContractMeta", "CreatedAt",
    "Embedded", "FieldMeta", "FieldRef", "Filters", "Generated", "Id", "Index", "IndexCheck",
    "IndexPlan", "IndexSpec", "Internal", "Model", "ModelMeta", "NotPersisted", "OdeemContext",
    "Page", "PagedFilters", "Ref", "Revision", "UniqueIndex", "UpdatedAt", "contract_metadata",
    "declared_indexes", "default", "default_factory", "filter_by", "load_refs", "materialize",
    "metadata", "omitted", "save_command", "sort_by", "transaction",
]  # fmt: skip
