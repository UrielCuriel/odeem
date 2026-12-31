"""Background tasks stored in MongoDB, next to the data they are about."""

from importlib.metadata import version as _version

from .errors import (
    InvalidTaskError,
    TaskConflictError,
    TaskError,
    TaskIndexError,
    TaskLostError,
    WorkerConfigurationError,
)
from .tasks import Enqueued, Task, TaskCounts, TaskRecord, cancel, retry, task_counts
from .worker import Run, Worker, default_backoff

__version__ = _version("odeem-tasks")

__all__ = [
    "Enqueued",
    "InvalidTaskError",
    "Run",
    "Task",
    "TaskConflictError",
    "TaskCounts",
    "TaskError",
    "TaskIndexError",
    "TaskLostError",
    "TaskRecord",
    "Worker",
    "WorkerConfigurationError",
    "__version__",
    "cancel",
    "default_backoff",
    "retry",
    "task_counts",
]
