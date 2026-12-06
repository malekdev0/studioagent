"""Persistence and queries for the scheduler's run history.

Monitoring lives in the database rather than in memory so that it survives the
dashboard being reloaded: every scheduled or manual run gets one row, updated
when it finishes. A row left `running` by a crash is marked interrupted the next
time the scheduler starts.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database.models import (
    RUN_STATUS_FAILED,
    RUN_STATUS_INTERRUPTED,
    RUN_STATUS_RUNNING,
    RUN_STATUS_SUCCEEDED,
    SchedulerRun,
    utcnow,
)

logger = logging.getLogger(__name__)


def start_run(
    session: Session,
    task: str,
    trigger: str,
    now: Optional[datetime] = None,
) -> SchedulerRun:
    """Insert the row for a run that is starting now."""
    run = SchedulerRun(
        task=task,
        trigger=trigger,
        status=RUN_STATUS_RUNNING,
        started_at=now or utcnow(),
    )
    session.add(run)
    session.commit()
    return run


def finish_run(
    session: Session,
    run_id: Optional[int],
    status: str,
    summary: Optional[str] = None,
    error: Optional[str] = None,
    details: Optional[dict[str, int]] = None,
    now: Optional[datetime] = None,
) -> None:
    """Close a run row; a missing row (for example a purge) is not an error."""
    if run_id is None:
        return
    run = session.get(SchedulerRun, run_id)
    if run is None:
        logger.warning("Scheduler run %s no longer exists", run_id)
        return
    run.status = status
    run.summary = summary
    run.error = error[:4000] if error else None
    if details is not None:
        try:
            run.details = json.dumps(details, sort_keys=True)
        except (TypeError, ValueError):  # pragma: no cover - counts are always serialisable
            run.details = None
    run.finished_at = now or utcnow()
    session.commit()


def mark_interrupted_runs(session: Session, now: Optional[datetime] = None) -> int:
    """Close runs left open by a crash or a hard stop."""
    now = now or utcnow()
    rows = session.scalars(
        select(SchedulerRun).where(SchedulerRun.status == RUN_STATUS_RUNNING)
    ).all()
    for run in rows:
        run.status = RUN_STATUS_INTERRUPTED
        run.finished_at = now
        run.summary = "Interrupted: the application stopped while this run was in progress."
    if rows:
        session.commit()
        logger.warning("Marked %s interrupted scheduler run(s)", len(rows))
    return len(rows)


def recent_runs(session: Session, limit: int = 25) -> list[SchedulerRun]:
    """Newest runs first."""
    return list(
        session.scalars(
            select(SchedulerRun)
            .order_by(SchedulerRun.started_at.desc(), SchedulerRun.id.desc())
            .limit(limit)
        ).all()
    )


def latest_run(session: Session, task: str) -> Optional[SchedulerRun]:
    return session.scalar(
        select(SchedulerRun)
        .where(SchedulerRun.task == task)
        .order_by(SchedulerRun.started_at.desc(), SchedulerRun.id.desc())
        .limit(1)
    )


def run_stats(session: Session, hours: int = 24, now: Optional[datetime] = None) -> dict[str, int]:
    """Counts of scheduled/manual work in the recent window."""
    now = now or utcnow()
    since = now - timedelta(hours=hours)
    rows = session.execute(
        select(SchedulerRun.status, func.count(SchedulerRun.id))
        .where(SchedulerRun.started_at >= since)
        .group_by(SchedulerRun.status)
    ).all()
    by_status = {status: int(count) for status, count in rows}
    total = sum(by_status.values())
    return {
        "total": total,
        "succeeded": by_status.get(RUN_STATUS_SUCCEEDED, 0),
        "failed": by_status.get(RUN_STATUS_FAILED, 0),
        "interrupted": by_status.get(RUN_STATUS_INTERRUPTED, 0),
        "skipped": by_status.get("skipped", 0),
        "running": by_status.get(RUN_STATUS_RUNNING, 0),
    }


def run_details(run: SchedulerRun) -> dict[str, int]:
    """Stored counts for one run (empty when absent or unreadable)."""
    if not run.details:
        return {}
    try:
        data = json.loads(run.details)
    except (TypeError, ValueError):
        return {}
    return {str(key): int(value) for key, value in data.items()} if isinstance(data, dict) else {}
