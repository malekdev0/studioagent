"""Persistent discovery queue.

The queue is the memory of the discovery engine: which regions/categories have
been searched, what failed, when to run next. It survives restarts because it
lives in the SQLite database.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config.settings import DiscoverySettings
from database.models import DiscoveryJob, JobStatus, utcnow
from discovery.sources.base import DiscoverySource, JobSpec, SourceError, Subdivision

logger = logging.getLogger(__name__)


def to_spec(job: DiscoveryJob) -> JobSpec:
    return JobSpec(
        id=job.id,
        source=job.source,
        country=job.country,
        region_key=job.region_key,
        region_name=job.region_name,
        area_field=job.area_field,
        area_code=job.area_code,
        category=job.category,
        attempts=job.attempts,
    )


def ensure_plan(
    session: Session,
    source: DiscoverySource,
    settings: DiscoverySettings,
    now: Optional[datetime] = None,
) -> int:
    """Create missing jobs, expanding coverage gradually.

    Countries with the fewest planned jobs are planned first so worldwide
    coverage grows evenly; within a country, categories with the fewest jobs are
    planned first, which spreads discovery across industries. Each cycle only
    adds a bounded number of jobs, so the world is never requested at once.
    """
    now = now or utcnow()
    budget = settings.max_new_jobs_per_cycle
    created = 0

    counts = dict(
        session.execute(
            select(DiscoveryJob.country, func.count(DiscoveryJob.id))
            .where(DiscoveryJob.source == source.name)
            .group_by(DiscoveryJob.country)
        ).all()
    )

    plan_categories = settings.effective_categories
    if not plan_categories:
        return 0

    countries = sorted(
        settings.countries,
        key=lambda code: (counts.get(code, 0), settings.countries.index(code)),
    )

    for country in countries[: settings.max_plan_countries_per_cycle]:
        if created >= budget:
            break

        existing = {
            (region_key, category)
            for region_key, category in session.execute(
                select(DiscoveryJob.region_key, DiscoveryJob.category).where(
                    DiscoveryJob.source == source.name,
                    DiscoveryJob.country == country,
                )
            ).all()
        }

        try:
            subdivisions = source.fetch_subdivisions(country)
        except SourceError as exc:
            logger.warning(
                "Could not list subdivisions for %s (%s); planning country-level area",
                country,
                exc,
            )
            subdivisions = [Subdivision(code=country, name=None, level="ISO3166-1")]

        category_counts = dict(
            session.execute(
                select(DiscoveryJob.category, func.count(DiscoveryJob.id))
                .where(
                    DiscoveryJob.source == source.name,
                    DiscoveryJob.country == country,
                )
                .group_by(DiscoveryJob.category)
            ).all()
        )
        categories = sorted(
            plan_categories,
            key=lambda key: (category_counts.get(key, 0), plan_categories.index(key)),
        )

        for subdivision in subdivisions:
            for category in categories:
                if created >= budget:
                    return created
                if (subdivision.code, category) in existing:
                    continue
                job = DiscoveryJob(
                    source=source.name,
                    country=country,
                    region_key=subdivision.code,
                    region_name=subdivision.name,
                    area_field=subdivision.level,
                    area_code=subdivision.code,
                    category=category,
                    status=JobStatus.PENDING,
                    attempts=0,
                    next_run=now,
                )
                try:
                    # A savepoint keeps the rest of the plan when one job
                    # already exists (e.g. planned by another process).
                    with session.begin_nested():
                        session.add(job)
                except IntegrityError:
                    existing.add((subdivision.code, category))
                    continue
                created += 1

    session.commit()
    if created:
        logger.info("Discovery plan expanded with %s new jobs", created)
    return created


def claim_due_jobs(
    session: Session,
    limit: int,
    now: Optional[datetime] = None,
    exclude_categories: Optional[list[str]] = None,
) -> list[JobSpec]:
    """Atomically claim due jobs by marking them running.

    Jobs whose category the user filtered out are left untouched, so the filter
    applies immediately without deleting any queued work.
    """
    now = now or utcnow()
    query = select(DiscoveryJob).where(
        DiscoveryJob.next_run.is_not(None),
        DiscoveryJob.next_run <= now,
        DiscoveryJob.status.in_(
            [JobStatus.PENDING, JobStatus.DONE, JobStatus.FAILED]
        ),
    )
    if exclude_categories:
        query = query.where(DiscoveryJob.category.notin_(list(exclude_categories)))
    jobs = (
        session.scalars(
            query.order_by(DiscoveryJob.next_run.asc(), DiscoveryJob.id.asc()).limit(
                limit
            )
        )
        .unique()
        .all()
    )

    claimed: list[JobSpec] = []
    for job in jobs:
        job.status = JobStatus.RUNNING
        job.last_run = now
        claimed.append(to_spec(job))

    session.commit()
    return claimed


def mark_success(
    session: Session,
    job_id: int,
    businesses_found: int,
    settings: DiscoverySettings,
    now: Optional[datetime] = None,
) -> None:
    now = now or utcnow()
    job = session.get(DiscoveryJob, job_id)
    if job is None:
        logger.error("Completed discovery job %s no longer exists", job_id)
        return
    job.status = JobStatus.DONE
    job.attempts = 0
    job.error = None
    job.businesses_found = businesses_found
    job.last_run = now
    # A completed area is revisited rarely, so new areas are discovered instead
    # of repeatedly re-fetching the same businesses.
    job.next_run = now + timedelta(hours=settings.revisit_interval_hours)
    session.commit()


def mark_failure(
    session: Session,
    job_id: int,
    error: str,
    settings: DiscoverySettings,
    now: Optional[datetime] = None,
) -> None:
    now = now or utcnow()
    job = session.get(DiscoveryJob, job_id)
    if job is None:
        logger.error("Failed discovery job %s no longer exists", job_id)
        return
    job.attempts = (job.attempts or 0) + 1
    job.error = error[:4000]
    job.last_run = now

    if job.attempts >= settings.max_attempts:
        job.status = JobStatus.FAILED
        job.next_run = None
        logger.error(
            "Discovery job %s failed permanently after %s attempts: %s",
            job_id,
            job.attempts,
            error,
        )
    else:
        job.status = JobStatus.FAILED
        delay_minutes = min(24 * 60, 15 * (2 ** (job.attempts - 1)))
        job.next_run = now + timedelta(minutes=delay_minutes)
        logger.warning(
            "Discovery job %s failed (attempt %s/%s); retrying in %s minutes",
            job_id,
            job.attempts,
            settings.max_attempts,
            delay_minutes,
        )
    session.commit()


def recover_interrupted_jobs(session: Session, now: Optional[datetime] = None) -> int:
    """Reset jobs left 'running' by a crash/restart so they run again."""
    now = now or utcnow()
    stale = session.scalars(
        select(DiscoveryJob).where(DiscoveryJob.status == JobStatus.RUNNING)
    ).all()
    for job in stale:
        job.status = JobStatus.PENDING
        job.next_run = job.next_run or now
        job.error = (job.error or "") + " [recovered after interruption]"
        job.error = job.error.strip()[:4000]
    if stale:
        session.commit()
        logger.warning("Recovered %s interrupted discovery jobs", len(stale))
    return len(stale)


def reset_failed_jobs(session: Session, now: Optional[datetime] = None) -> int:
    """Requeue permanently failed jobs (manual retry)."""
    now = now or utcnow()
    jobs = session.scalars(
        select(DiscoveryJob).where(DiscoveryJob.status == JobStatus.FAILED)
    ).all()
    for job in jobs:
        job.status = JobStatus.PENDING
        job.attempts = 0
        job.error = None
        job.next_run = now
    if jobs:
        session.commit()
    return len(jobs)


def revive_exhausted_jobs(
    session: Session, limit: int = 50, now: Optional[datetime] = None
) -> int:
    """Requeue jobs that used up every attempt, so discovery heals itself.

    A public Overpass outage can fail the same jobs three times in a row, and a
    permanently failed job would otherwise be dead for good: it is never due
    again and the plan never re-creates it. Reviving a bounded number each cycle
    keeps the autopilot working without deleting any coverage.
    """
    now = now or utcnow()
    jobs = (
        session.scalars(
            select(DiscoveryJob)
            .where(
                DiscoveryJob.status == JobStatus.FAILED,
                DiscoveryJob.next_run.is_(None),
            )
            .order_by(DiscoveryJob.id.asc())
            .limit(max(1, int(limit)))
        )
        .unique()
        .all()
    )
    for job in jobs:
        job.status = JobStatus.PENDING
        job.attempts = 0
        job.next_run = now
    if jobs:
        session.commit()
        logger.info("Revived %s exhausted discovery jobs", len(jobs))
    return len(jobs)


def queue_stats(session: Session) -> dict[str, int]:
    rows = session.execute(
        select(DiscoveryJob.status, func.count(DiscoveryJob.id)).group_by(DiscoveryJob.status)
    ).all()
    stats = {status: 0 for status in JobStatus.ALL}
    for status, count in rows:
        stats[status] = int(count)
    stats["total"] = sum(stats[status] for status in JobStatus.ALL)
    return stats


def last_successful_discovery(session: Session) -> Optional[datetime]:
    return session.scalar(
        select(func.max(DiscoveryJob.last_run)).where(DiscoveryJob.status == JobStatus.DONE)
    )


def next_scheduled_discovery(session: Session) -> Optional[datetime]:
    return session.scalar(
        select(func.min(DiscoveryJob.next_run)).where(
            DiscoveryJob.next_run.is_not(None),
            DiscoveryJob.status.in_([JobStatus.PENDING, JobStatus.DONE, JobStatus.FAILED]),
        )
    )
