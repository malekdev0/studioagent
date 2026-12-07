"""Live progress of the running autopilot loop.

The scheduler runs the loop in a background thread; the dashboard reads this
in-memory snapshot while it works. Nothing here is persisted: a loop's progress
belongs to the process that is running it, exactly like the scheduler itself.

Every function is safe to call when no loop is running (a step reporting from a
stand-alone task simply updates nothing), and the UI never breaks a run: the
reporting helpers swallow their own errors.
"""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional, Sequence

from database.models import utcnow

LOOP_IDLE = "idle"
LOOP_RUNNING = "running"
LOOP_SUCCEEDED = "succeeded"
LOOP_FAILED = "failed"

STEP_PENDING = "pending"
STEP_RUNNING = "running"
STEP_DONE = "done"
STEP_FAILED = "failed"

ProgressReporter = Callable[..., None]


@dataclass
class StepState:
    """One step of the loop (discovery, inspection, scoring)."""

    label: str
    status: str = STEP_PENDING
    done: int = 0
    total: int = 0
    note: str = ""
    # "s" when the counts are seconds (the time-boxed search step).
    unit: str = ""
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    last_update: Optional[datetime] = None

    def stalled_seconds(self) -> float:
        """Seconds since this step last reported anything."""
        if self.status != STEP_RUNNING:
            return 0.0
        since = self.last_update or self.started_at
        if since is None:
            return 0.0
        return max(0.0, (utcnow() - since).total_seconds())

    @property
    def fraction(self) -> float:
        """0..1, using the item counts when they are known."""
        if self.status in (STEP_DONE, STEP_FAILED):
            return 1.0
        if self.status == STEP_PENDING:
            return 0.0
        if self.total > 0:
            return max(0.0, min(1.0, self.done / self.total))
        return 0.0


@dataclass
class LoopState:
    """A read-only snapshot of the current or last loop."""

    status: str = LOOP_IDLE
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    summary: str = ""
    steps: tuple[StepState, ...] = field(default_factory=tuple)

    @property
    def is_running(self) -> bool:
        return self.status == LOOP_RUNNING

    @property
    def percent(self) -> int:
        """Overall completion across all steps, 0..100.

        A running loop never reports 100: the last percent of each step is its
        final commit and bookkeeping, and showing "100%" while that happens made
        a finishing loop look stuck.
        """
        if not self.steps:
            return 0
        total = sum(step.fraction for step in self.steps)
        percent = int(round(100 * total / len(self.steps)))
        return min(99, percent) if self.is_running else percent

    @property
    def current_step(self) -> Optional[StepState]:
        for step in self.steps:
            if step.status == STEP_RUNNING:
                return step
        return None

    @property
    def items_done(self) -> int:
        return sum(step.done for step in self.steps if step.status != STEP_PENDING)

    @property
    def items_total(self) -> int:
        return sum(step.total for step in self.steps if step.status != STEP_PENDING)


class LoopProgress:
    """Thread-safe holder for the live loop snapshot."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state = LoopState()

    # ------------------------------------------------------------- lifecycle
    def begin(self, steps: Sequence[str]) -> None:
        with self._lock:
            self._state = LoopState(
                status=LOOP_RUNNING,
                started_at=utcnow(),
                steps=tuple(StepState(label=label) for label in steps),
            )

    def start_step(self, label: str) -> None:
        with self._lock:
            step = self._step_locked(label)
            if step is None or self._state.status != LOOP_RUNNING:
                return
            step.status = STEP_RUNNING
            step.started_at = step.started_at or utcnow()
            step.finished_at = None

    def update(
        self,
        label: str,
        done: Optional[int] = None,
        total: Optional[int] = None,
        note: Optional[str] = None,
        unit: Optional[str] = None,
    ) -> None:
        with self._lock:
            step = self._step_locked(label)
            if step is None or self._state.status != LOOP_RUNNING:
                return
            if step.status == STEP_PENDING:
                step.status = STEP_RUNNING
                step.started_at = step.started_at or utcnow()
            step.last_update = utcnow()
            if unit is not None:
                step.unit = str(unit)
            if done is not None:
                step.done = max(0, int(done))
            if total is not None:
                step.total = max(0, int(total))
            if note is not None:
                step.note = str(note)

    def finish_step(self, label: str, summary: str = "", failed: bool = False) -> None:
        with self._lock:
            step = self._step_locked(label)
            if step is None:
                return
            step.status = STEP_FAILED if failed else STEP_DONE
            step.finished_at = utcnow()
            step.last_update = step.finished_at
            if step.total and step.done < step.total and not failed:
                step.done = step.total
            if summary:
                step.note = str(summary)

    def finish(self, summary: str = "", failed: bool = False) -> None:
        with self._lock:
            if self._state.status != LOOP_RUNNING:
                return
            for step in self._state.steps:
                if step.status in (STEP_PENDING, STEP_RUNNING):
                    step.status = STEP_FAILED if failed else STEP_DONE
                    step.finished_at = step.finished_at or utcnow()
            self._state.status = LOOP_FAILED if failed else LOOP_SUCCEEDED
            self._state.finished_at = utcnow()
            self._state.summary = str(summary or "")

    def reset(self) -> None:
        """Forget the current loop (used by tests and a fresh start)."""
        with self._lock:
            self._state = LoopState()

    # ----------------------------------------------------------------- reads
    def snapshot(self) -> LoopState:
        with self._lock:
            return copy.deepcopy(self._state)

    def reporter(self, label: str, unit: str = "") -> ProgressReporter:
        """A callable(done, total, note) that updates one step and never raises."""

        def report(done: int = 0, total: int = 0, note: str = "") -> None:
            try:
                self.update(label, done=done, total=total, note=note, unit=unit)
            except Exception:  # noqa: BLE001 - progress must never break the work
                pass

        return report

    # -------------------------------------------------------------- internal
    def _step_locked(self, label: str) -> Optional[StepState]:
        for step in self._state.steps:
            if step.label == label:
                return step
        return None


_progress = LoopProgress()


def get_progress() -> LoopProgress:
    """The process-wide progress tracker used by the loop and the dashboard."""
    return _progress


def current() -> LoopState:
    """Snapshot of the current (or last) loop."""
    return _progress.snapshot()


def reset() -> None:
    _progress.reset()


def begin_loop(steps: Sequence[str]) -> None:
    _progress.begin(steps)


def start_step(label: str) -> None:
    _progress.start_step(label)


def update_step(
    label: str,
    done: Optional[int] = None,
    total: Optional[int] = None,
    note: Optional[str] = None,
    unit: Optional[str] = None,
) -> None:
    _progress.update(label, done=done, total=total, note=note, unit=unit)


def finish_step(label: str, summary: str = "", failed: bool = False) -> None:
    _progress.finish_step(label, summary=summary, failed=failed)


def finish_loop(summary: str = "", failed: bool = False) -> None:
    _progress.finish(summary=summary, failed=failed)


def reporter(label: str, unit: str = "") -> ProgressReporter:
    return _progress.reporter(label, unit=unit)
