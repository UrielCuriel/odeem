"""Background tasks stored in MongoDB, next to the data they are about."""

from importlib.metadata import version as _version

from .calendars import Calendar, daily, every, monthly
from .errors import (
    CalendarError,
    InvalidTaskError,
    TaskConflictError,
    TaskError,
    TaskIndexError,
    TaskLostError,
    WorkerConfigurationError,
)
from .schedules import LastOccurrence, ScheduleRecord
from .tasks import Enqueued, Task, TaskCounts, TaskRecord, cancel, retry, task_counts
from .worker import Run, Worker, default_backoff

__version__ = _version("odeem-tasks")

__all__ = [
    "Calendar",
    "CalendarError",
    "Enqueued",
    "InvalidTaskError",
    "LastOccurrence",
    "Run",
    "ScheduleRecord",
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
    "daily",
    "default_backoff",
    "every",
    "monthly",
    "retry",
    "task_counts",
]
