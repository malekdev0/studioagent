"""Discovery queue, scheduling, retry and recovery tests."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from database.models import DiscoveryJob, JobStatus, utcnow
from discovery.queue import (
    claim_due_jobs,
    ensure_plan,
    last_successful_discovery,
    mark_failure,
    mark_success,
    next_scheduled_discovery,
    queue_stats,
    recover_interrupted_jobs,
    reset_failed_jobs,
    revive_exhausted_jobs,
)
from tests.conftest import FakeSource


def _jobs(session) -> list[DiscoveryJob]:
    return list(session.scalars(select(DiscoveryJob).order_by(DiscoveryJob.id)))


def test_plan_creates_one_job_per_area_and_category(session, settings, fake_source):
    created = ensure_plan(session, fake_source, settings)

    expected = len(fake_source.subdivisions) * len(settings.categories)
    assert created == expected
    jobs = _jobs(session)
    assert len(jobs) == expected
    assert all(job.status == JobStatus.PENDING for job in jobs)
    assert all(job.next_run is not None for job in jobs)
    assert {job.category for job in jobs} == set(settings.categories)


def test_plan_is_idempotent(session, settings, fake_source):
    ensure_plan(session, fake_source, settings)
    created_again = ensure_plan(session, fake_source, settings)

    assert created_again == 0
    assert len(_jobs(session)) == 4


def test_plan_respects_the_per_cycle_budget(session, settings, fake_source):
    settings.max_new_jobs_per_cycle = 3
    created = ensure_plan(session, fake_source, settings)

    assert created == 3
    assert len(_jobs(session)) == 3


def test_plan_falls_back_to_country_level_area_when_subdivisions_fail(
    session, settings
):
    from discovery.sources.base import SourceError, Subdivision

    class FailingSubdivisionSource(FakeSource):
        def fetch_subdivisions(self, country):
            raise SourceError("overpass unavailable")

    source = FailingSubdivisionSource()
    source.subdivisions = [Subdivision(code="DE", name=None, level="ISO3166-1")]

    created = ensure_plan(session, source, settings)

    assert created == len(settings.categories)
    assert all(job.region_key == "DE" for job in _jobs(session))
    assert all(job.area_field == "ISO3166-1" for job in _jobs(session))


def test_claim_due_jobs_marks_them_running(session, settings, fake_source):
    ensure_plan(session, fake_source, settings)

    claimed = claim_due_jobs(session, limit=3)

    assert len(claimed) == 3
    assert all(spec.id for spec in claimed)
    running = [job for job in _jobs(session) if job.status == JobStatus.RUNNING]
    assert len(running) == 3


def test_claim_ignores_jobs_scheduled_in_the_future(session, settings, fake_source):
    ensure_plan(session, fake_source, settings)
    session.query(DiscoveryJob).update({DiscoveryJob.next_run: utcnow() + timedelta(hours=1)})
    session.commit()

    assert claim_due_jobs(session, limit=5) == []


def test_success_marks_done_and_schedules_revisit(session, settings, fake_source):
    ensure_plan(session, fake_source, settings)
    spec = claim_due_jobs(session, limit=1)[0]
    now = utcnow()

    mark_success(session, spec.id, businesses_found=12, settings=settings, now=now)

    job = session.get(DiscoveryJob, spec.id)
    assert job.status == JobStatus.DONE
    assert job.attempts == 0
    assert job.error is None
    assert job.businesses_found == 12
    assert job.next_run == now + timedelta(hours=settings.revisit_interval_hours)


def test_failure_backs_off_then_fails_permanently(session, settings, fake_source):
    ensure_plan(session, fake_source, settings)
    spec = claim_due_jobs(session, limit=1)[0]
    now = utcnow()

    mark_failure(session, spec.id, "HTTP 429", settings, now=now)
    job = session.get(DiscoveryJob, spec.id)
    assert job.status == JobStatus.FAILED
    assert job.attempts == 1
    assert job.next_run == now + timedelta(minutes=15)

    mark_failure(session, spec.id, "HTTP 429", settings, now=now)
    mark_failure(session, spec.id, "HTTP 500", settings, now=now)
    job = session.get(DiscoveryJob, spec.id)
    assert job.status == JobStatus.FAILED
    assert job.attempts == settings.max_attempts
    assert job.next_run is None
    assert "HTTP 500" in (job.error or "")


def test_interrupted_jobs_are_recovered(session, settings, fake_source):
    ensure_plan(session, fake_source, settings)
    spec = claim_due_jobs(session, limit=1)[0]

    recovered = recover_interrupted_jobs(session)

    assert recovered == 1
    job = session.get(DiscoveryJob, spec.id)
    assert job.status == JobStatus.PENDING
    assert job.next_run is not None
    assert "recovered after interruption" in (job.error or "")


def test_reset_failed_jobs_requeues_them(session, settings, fake_source):
    ensure_plan(session, fake_source, settings)
    spec = claim_due_jobs(session, limit=1)[0]
    for _ in range(settings.max_attempts):
        mark_failure(session, spec.id, "boom", settings)
    assert session.get(DiscoveryJob, spec.id).next_run is None

    count = reset_failed_jobs(session)

    job = session.get(DiscoveryJob, spec.id)
    assert count == 1
    assert job.status == JobStatus.PENDING
    assert job.attempts == 0
    assert job.next_run is not None


def test_exhausted_jobs_are_revived_so_discovery_heals_itself(session, settings, fake_source):
    ensure_plan(session, fake_source, settings)
    spec = claim_due_jobs(session, limit=1)[0]
    for _ in range(settings.max_attempts):
        mark_failure(session, spec.id, "Overpass is unavailable (HTTP 502)", settings)
    assert session.get(DiscoveryJob, spec.id).next_run is None

    revived = revive_exhausted_jobs(session)

    job = session.get(DiscoveryJob, spec.id)
    assert revived == 1
    assert job.status == JobStatus.PENDING
    assert job.attempts == 0
    assert job.next_run is not None
    # Already queued work is not touched twice.
    assert revive_exhausted_jobs(session) == 0


def test_queue_stats_and_schedule_helpers(session, settings, fake_source):
    ensure_plan(session, fake_source, settings)
    spec = claim_due_jobs(session, limit=1)[0]
    now = utcnow()
    mark_success(session, spec.id, businesses_found=1, settings=settings, now=now)

    stats = queue_stats(session)

    assert stats["total"] == 4
    assert stats[JobStatus.DONE] == 1
    assert stats[JobStatus.PENDING] == 3
    assert last_successful_discovery(session) == now
    assert next_scheduled_discovery(session) is not None
