"""Background automation: the process-wide scheduler and its monitoring.

The dashboard asks for the scheduler with `get_scheduler()`. It is created lazily
and only starts when the user presses Start, so opening StudioAgent never begins
network work on its own.
"""

from __future__ import annotations

import threading
from typing import Optional

from scheduler.service import (
    STATE_PAUSED,
    STATE_RUNNING,
    STATE_STOPPED,
    TASK_LABELS,
    SchedulerService,
    SchedulerStatus,
    TaskStatus,
    default_tasks,
)

_scheduler: Optional[SchedulerService] = None
_lock = threading.Lock()


def get_scheduler() -> SchedulerService:
    """The scheduler for this process (created on first use)."""
    global _scheduler
    with _lock:
        if _scheduler is None:
            _scheduler = SchedulerService()
        return _scheduler


def reset_scheduler() -> None:
    """Stop and forget the scheduler (used by tests and scripts)."""
    global _scheduler
    with _lock:
        if _scheduler is not None:
            _scheduler.stop()
        _scheduler = None


__all__ = [
    "STATE_PAUSED",
    "STATE_RUNNING",
    "STATE_STOPPED",
    "TASK_LABELS",
    "SchedulerService",
    "SchedulerStatus",
    "TaskStatus",
    "default_tasks",
    "get_scheduler",
    "reset_scheduler",
]
