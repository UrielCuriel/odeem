"""Odeem errors. Messages name the model and path, never the values."""


class OdeemError(Exception):
    """Base class of every error raised by the library."""


class InvalidModelError(OdeemError):
    """A model declaration is ambiguous or contradictory."""


class InvalidContractError(OdeemError):
    """A contract is not compatible with its source model."""


class InvalidQueryError(OdeemError):
    """A query or write is not valid for the model."""


class InvalidValueError(InvalidQueryError):
    """The value does not match the type of the field."""


class ConflictingUpdateError(InvalidQueryError):
    """Two operators write the same path, or a parent and its child."""


class UnsupportedBsonTypeError(OdeemError):
    """The codec has no defined BSON representation for the value."""


class NotFoundError(OdeemError):
    """One document was required and none was found."""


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
