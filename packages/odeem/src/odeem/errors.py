"""Odeem errors. Messages name the model and path, never the values."""

from collections.abc import Mapping, Sequence
from typing import Any


class OdeemError(Exception):
    """Base class of every error raised by the library."""


class InvalidModelError(OdeemError):
    """A model declaration is ambiguous or contradictory."""


class InvalidIndexError(OdeemError):
    """An index declaration is not valid for MongoDB or for its model."""


class InvalidContractError(OdeemError):
    """A contract is not compatible with its source model."""


class InvalidQueryError(OdeemError):
    """A query or write is not valid for the model."""


class InvalidCursorError(InvalidQueryError):
    """The page cursor is damaged, or belongs to another query."""


class InvalidValueError(InvalidQueryError):
    """The value does not match the type of the field."""


class ConflictingUpdateError(InvalidQueryError):
    """Two operators write the same path, or a parent and its child."""


class UnsupportedBsonTypeError(OdeemError):
    """The codec has no defined BSON representation for the value."""


class NotFoundError(OdeemError):
    """One document was required and none was found."""


class NotLoadedError(OdeemError):
    """`save()` was called on an instance that did not come from MongoDB."""


class StaleDocumentError(OdeemError):
    """The stored document changed in a way that is incompatible with the write."""


class RevisionConflictError(StaleDocumentError):
    """The document has a different revision than the one that was read."""


class UnknownKindError(OdeemError):
    """A stored document is of a kind that no model declares, or whose module is not imported."""


class StoredTypeError(OdeemError):
    """A stored value that a group uses has a type that its field does not accept."""


class UnknownFieldsError(OdeemError):
    """The write would erase stored fields that the model does not declare."""


class PartialWriteError(OdeemError):
    """Some documents of a bulk write were rejected. The others were written.

    `__cause__` is a `WriteConcernError` if, in addition, those were not confirmed as asked.
    """

    def __init__(self, message: str, *, written: Sequence[Any], failed: Mapping[int, Exception]):
        super().__init__(message)
        self.written = written
        """What was written: entities, or the upserts of `upsert_many()`.

        In a transaction, it is only stored if it commits.
        """
        self.failed = failed
        """Error of each rejected document, by its position in what was passed."""


class MultipleResultsError(OdeemError):
    """At most one document was expected and more were found."""


class ContextError(OdeemError):
    """Base class of execution scope errors."""


class NoActiveContextError(ContextError):
    """There is no active scope and no explicit `using=`."""


class ExpiredContextError(ContextError):
    """The inherited scope or the cursor belongs to a closed block."""


class ContextMismatchError(ContextError):
    """The operation targets a scope other than its own."""


class ScopeExitError(ContextError):
    """The block was closed from a task or context other than the one that opened it."""


class TransactionError(ContextError):
    """Disallowed use of an active transaction."""


class UnsupportedTransactionError(TransactionError):
    """The MongoDB topology does not support transactions."""


class UnknownCommitResultError(TransactionError):
    """The server did not confirm whether the commit was applied."""
