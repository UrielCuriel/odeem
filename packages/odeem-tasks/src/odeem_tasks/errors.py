"""Errors of the queue. They name the kind and the identity of a task, never its data."""

from odeem.errors import OdeemError


class TaskError(OdeemError):
    """Base of the errors of `odeem-tasks`."""


class InvalidTaskError(TaskError):
    """A task, a handler or an option is not valid. Nothing was sent."""


class TaskConflictError(TaskError):
    """Another task has the identity, or an active one has the key."""


class TaskIndexError(TaskError):
    """`odeem_tasks` lacks an index that the operation relies on, or it is another one."""


class WorkerConfigurationError(TaskError):
    """The client of the worker does not ask for what its guarantees need."""


class TaskLostError(TaskError):
    """The task no longer belongs to this run: another worker has it, or it was cancelled."""


class CalendarError(TaskError):
    """The calendar of a schedule failed or returned a date that is not valid."""
