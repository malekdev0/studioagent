"""Continuous background scheduling for the discovery and inspection batches.

One `SchedulerService` owns an APScheduler background scheduler with one job per
batch. It can be started, paused, resumed and stopped at any time, and every run
is recorded in the `scheduler_runs` table so monitoring survives reloads.

Design notes:

* Only one scheduler exists per process; the dashboard gets it from
  `scheduler.get_scheduler()`.
* Jobs run in APScheduler's worker threads, each with its own database session.
  SQLite runs in WAL mode, so the dashboard can read while a batch writes.
* The tasks themselves are injected, which is what the tests use to run
  deterministic work instead of the network.
* A task that raises is recorded as failed; the schedule keeps running.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from apscheduler.schedulers.background import BackgroundScheduler

from database.connection import get_session_factory
from database.models import (
    RUN_STATUS_FAILED,
    RUN_STATUS_SKIPPED,
    RUN_STATUS_SUCCEEDED,
    RUN_TRIGGER_MANUAL,
    RUN_TRIGGER_SCHEDULED,
    TASK_DISCOVERY,
    TASK_INSPECTION,
    TASK_PIPELINE,
    utcnow,
)
from scheduler.monitoring import finish_run, mark_interrupted_runs, start_run
from scheduler.tasks import (
    TaskOutcome,
    run_discovery_cycle,
    run_full_loop,
    run_inspection_batch,
)

logger = logging.getLogger(__name__)

STATE_STOPPED = "stopped"
STATE_RUNNING = "running"
STATE_PAUSED = "paused"

TASK_LABELS: dict[str, str] = {
    TASK_PIPELINE: "Full loop",
    TASK_DISCOVERY: "Discovery cycle",
    TASK_INSPECTION: "Website inspection",
}

TaskRunner = Callable[[], TaskOutcome]


@dataclass(frozen=True)
class TaskStatus:
    """Public view of one scheduled task."""

    task: str
    label: str
    interval_minutes: Optional[int] = None
    next_run: Optional[datetime] = None
    active: bool = False


@dataclass(frozen=True)
class SchedulerStatus:
    """Public snapshot of the scheduler, used by the dashboard."""

    state: str
    started_at: Optional[datetime] = None
    tasks: tuple[TaskStatus, ...] = field(default_factory=tuple)
    active_tasks: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_running(self) -> bool:
        return self.state == STATE_RUNNING

    def task(self, name: str) -> Optional[TaskStatus]:
        for task in self.tasks:
            if task.task == name:
                return task
        return None


def default_tasks() -> dict[str, TaskRunner]:
    return {
        TASK_PIPELINE: run_full_loop,
        TASK_DISCOVERY: run_discovery_cycle,
        TASK_INSPECTION: run_inspection_batch,
    }


class SchedulerService:
    """Start/pause/stop a background scheduler and record every run."""

    def __init__(
        self,
        session_factory=None,
        tasks: Optional[dict[str, TaskRunner]] = None,
    ) -> None:
        self._session_factory = session_factory or get_session_factory()
        self._tasks: dict[str, TaskRunner] = dict(tasks) if tasks is not None else default_tasks()
        self._scheduler: Optional[BackgroundScheduler] = None
        self._lock = threading.RLock()
        self._idle = threading.Condition(self._lock)
        self._active: set[str] = set()
        self._intervals: dict[str, int] = {}
        self._started_at: Optional[datetime] = None
        self._paused = False
        # A one-shot start runs the loop once and then shuts itself down.
        self._one_shot = False

    # ------------------------------------------------------------------ state
    @property
    def state(self) -> str:
        with self._lock:
            return self._state_locked()

    def _state_locked(self) -> str:
        if self._scheduler is None:
            return STATE_STOPPED
        return STATE_PAUSED if self._paused else STATE_RUNNING

    def status(self) -> SchedulerStatus:
        with self._lock:
            scheduler = self._scheduler
            tasks: list[TaskStatus] = []
            for name in self._tasks:
                job = scheduler.get_job(_job_id(name)) if scheduler is not None else None
                next_run = None
                if job is not None and job.next_run_time is not None:
                    next_run = _naive_utc(job.next_run_time)
                tasks.append(
                    TaskStatus(
                        task=name,
                        label=TASK_LABELS.get(name, name),
                        interval_minutes=self._intervals.get(name),
                        next_run=next_run,
                        active=name in self._active,
                    )
                )
            return SchedulerStatus(
                state=self._state_locked(),
                started_at=self._started_at,
                tasks=tuple(tasks),
                active_tasks=tuple(sorted(self._active)),
            )

    # ------------------------------------------------------------- lifecycle
    def start(
        self,
        intervals: dict[str, int],
        run_immediately: bool = False,
        repeat: bool = True,
    ) -> SchedulerStatus:
        """Start the given tasks (task name -> interval minutes).

        With ``repeat=False`` each task runs once, immediately, and the
        scheduler then stops by itself: nothing repeats on a timer.
        """
        cleaned = _clean_intervals(intervals, self._tasks)

        with self._lock:
            if self._scheduler is not None:
                return self.status()

            # Runs left open by a crash are closed before new work starts.
            self._close_interrupted_runs()

            scheduler = BackgroundScheduler(
                timezone="UTC",
                job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
            )
            now = utcnow()
            if repeat:
                for name, minutes in cleaned.items():
                    self._add_job(
                        scheduler,
                        name,
                        minutes,
                        first_run_at=now if run_immediately else now + timedelta(minutes=minutes),
                    )
            else:
                for name in cleaned:
                    self._add_one_shot_job(scheduler, name, now)
            scheduler.start()
            self._scheduler = scheduler
            self._intervals = cleaned
            self._started_at = now
            self._paused = False
            self._one_shot = not repeat

        if repeat:
            logger.info(
                "Scheduler started: %s",
                ", ".join(f"{name} every {minutes}m" for name, minutes in cleaned.items()),
            )
        else:
            logger.info("Scheduler started for a single run: %s", ", ".join(cleaned))
        return self.status()

    def pause(self) -> SchedulerStatus:
        """Stop firing scheduled runs; a run already in progress finishes."""
        with self._lock:
            if self._scheduler is None:
                return self.status()
            if not self._paused:
                self._scheduler.pause()
                self._paused = True
                logger.info("Scheduler paused")
            return self.status()

    def resume(self) -> SchedulerStatus:
        with self._lock:
            if self._scheduler is not None and self._paused:
                self._scheduler.resume()
                self._paused = False
                logger.info("Scheduler resumed")
            return self.status()

    def stop(self) -> SchedulerStatus:
        """Stop the scheduler; in-progress work is left to finish on its own."""
        with self._lock:
            scheduler = self._scheduler
            self._scheduler = None
            self._paused = False
            self._intervals = {}
            self._started_at = None
            self._one_shot = False
            if scheduler is not None:
                try:
                    scheduler.shutdown(wait=False)
                except Exception:  # noqa: BLE001 - stopping must always succeed
                    logger.exception("Scheduler shutdown raised")
                logger.info("Scheduler stopped")
            return self.status()

    def update_schedule(self, intervals: dict[str, int]) -> SchedulerStatus:
        """Apply new intervals, adding and removing tasks as needed."""
        cleaned = _clean_intervals(intervals, self._tasks)
        with self._lock:
            scheduler = self._scheduler
            if scheduler is None:
                self._intervals = cleaned
                return self.status()

            if self._one_shot:
                # Turning repetition back on converts a pending one-off run.
                self._one_shot = False
                for name in self._tasks:
                    try:
                        scheduler.remove_job(_one_shot_id(name))
                    except Exception:  # noqa: BLE001 - the job may already have run
                        pass

            for name in list(self._intervals):
                if name not in cleaned:
                    scheduler.remove_job(_job_id(name))

            now = utcnow()
            for name, minutes in cleaned.items():
                if scheduler.get_job(_job_id(name)) is None:
                    self._add_job(
                        scheduler,
                        name,
                        minutes,
                        first_run_at=now + timedelta(minutes=minutes),
                    )
                else:
                    scheduler.reschedule_job(
                        _job_id(name), trigger="interval", minutes=minutes
                    )
            self._intervals = cleaned
            logger.info("Scheduler schedule updated: %s", cleaned)
            return self.status()

    # ---------------------------------------------------------------- trigger
    def request_run(self, task: str) -> bool:
        """Queue one immediate run. False when it cannot be queued right now."""
        if task not in self._tasks:
            raise KeyError(f"Unknown scheduler task: {task}")

        with self._lock:
            scheduler = self._scheduler
            if scheduler is None or self._paused:
                return False
            if scheduler.get_job(_job_id(task)) is None:
                return False
            if task in self._active:
                return False
            scheduler.add_job(
                self._execute,
                "date",
                run_date=_aware(utcnow()),
                args=[task, RUN_TRIGGER_MANUAL],
                id=f"manual-{task}-{time.monotonic_ns()}",
                name=f"{TASK_LABELS.get(task, task)} (run now)",
                replace_existing=False,
                misfire_grace_time=60,
            )
            return True

    def wait_for_idle(self, timeout: float = 10.0) -> bool:
        """Wait until no task is running. Used by tests and scripts."""
        deadline = time.monotonic() + timeout
        with self._idle:
            while self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle.wait(remaining)
        return True

    # --------------------------------------------------------------- internal
    def _add_job(
        self,
        scheduler: BackgroundScheduler,
        task: str,
        minutes: int,
        first_run_at: datetime,
    ) -> None:
        scheduler.add_job(
            self._execute,
            "interval",
            minutes=minutes,
            args=[task, RUN_TRIGGER_SCHEDULED],
            id=_job_id(task),
            name=TASK_LABELS.get(task, task),
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            next_run_time=_aware(first_run_at),
        )

    def _add_one_shot_job(
        self,
        scheduler: BackgroundScheduler,
        task: str,
        run_at: datetime,
    ) -> None:
        scheduler.add_job(
            self._execute,
            "date",
            run_date=_aware(run_at),
            args=[task, RUN_TRIGGER_MANUAL],
            id=_one_shot_id(task),
            name=f"{TASK_LABELS.get(task, task)} (once)",
            replace_existing=True,
            max_instances=1,
            misfire_grace_time=60,
        )

    def _execute(self, task: str, trigger: str) -> None:
        """Run one task end to end and record it. Never raises."""
        with self._idle:
            if task in self._active:
                self._record_skipped(task, trigger)
                return
            self._active.add(task)

        run_id: Optional[int] = None
        try:
            with self._session_factory() as session:
                run_id = start_run(session, task, trigger).id
            outcome = self._tasks[task]()
        except Exception as exc:  # noqa: BLE001 - a failed run must not kill the schedule
            logger.exception("Scheduled %s run failed", task)
            self._finish(
                run_id,
                RUN_STATUS_FAILED,
                error=f"{type(exc).__name__}: {exc}",
            )
        else:
            summary = getattr(outcome, "summary", None) or str(outcome)
            details = getattr(outcome, "details", None)
            self._finish(run_id, RUN_STATUS_SUCCEEDED, summary=summary, details=details)
        finally:
            with self._idle:
                self._active.discard(task)
                self._idle.notify_all()
                stop_after = self._one_shot and not self._active
            if stop_after:
                # Stopping from inside a job thread would deadlock APScheduler,
                # so the shutdown runs on its own short-lived thread.
                threading.Thread(
                    target=self.stop, name="scheduler-one-shot-stop", daemon=True
                ).start()

    def _finish(
        self,
        run_id: Optional[int],
        status: str,
        summary: Optional[str] = None,
        error: Optional[str] = None,
        details: Optional[dict[str, int]] = None,
    ) -> None:
        try:
            with self._session_factory() as session:
                finish_run(
                    session,
                    run_id,
                    status,
                    summary=summary,
                    error=error,
                    details=details,
                )
        except Exception:  # noqa: BLE001 - recording must not break the schedule
            logger.exception("Could not record the outcome of scheduler run %s", run_id)

    def _record_skipped(self, task: str, trigger: str) -> None:
        try:
            with self._session_factory() as session:
                run = start_run(session, task, trigger)
                finish_run(
                    session,
                    run.id,
                    RUN_STATUS_SKIPPED,
                    summary="Skipped: the previous run of this task was still in progress.",
                )
        except Exception:  # noqa: BLE001
            logger.exception("Could not record a skipped %s run", task)

    def _close_interrupted_runs(self) -> int:
        try:
            with self._session_factory() as session:
                return mark_interrupted_runs(session)
        except Exception:  # noqa: BLE001 - monitoring is not worth failing a start
            logger.exception("Could not close interrupted scheduler runs")
            return 0


def _job_id(task: str) -> str:
    return f"scheduler:{task}"


def _one_shot_id(task: str) -> str:
    return f"scheduler-once:{task}"


def _clean_intervals(intervals: dict[str, int], tasks: dict[str, TaskRunner]) -> dict[str, int]:
    cleaned: dict[str, int] = {}
    for name, minutes in intervals.items():
        if name not in tasks:
            raise KeyError(f"Unknown scheduler task: {name}")
        minutes = int(minutes)
        if minutes < 1:
            raise ValueError(f"The interval for {name} must be at least 1 minute")
        cleaned[name] = minutes
    if not cleaned:
        raise ValueError("At least one task must be scheduled")
    return cleaned


def _aware(value: datetime) -> datetime:
    """APScheduler requires timezone-aware datetimes."""
    return value.replace(tzinfo=timezone.utc)


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)
