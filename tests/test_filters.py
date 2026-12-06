"""Tests for the business category filter (excluded categories)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from config.settings import DiscoverySettings
from dashboard.filters import hide_excluded
from database.models import Business, DiscoveryJob, JobStatus, utcnow
from discovery.engine import DiscoveryEngine
from discovery.queue import claim_due_jobs, ensure_plan
from leads.manager import LeadManager
from opportunities.engine import analysis_stats
from tests.conftest import FakeSource, make_business


def _settings(**overrides) -> DiscoverySettings:
    data = {
        "countries": ["DE"],
        "categories": ["cafes", "restaurants"],
        "min_seconds_between_requests": 0,
        "result_limit_per_job": 10,
        "max_jobs_per_cycle": 5,
        "max_new_jobs_per_cycle": 50,
        "request_timeout_seconds": 30,
    }
    data.update(overrides)
    return DiscoverySettings(**data)


def test_effective_categories_drop_the_excluded_ones():
    settings = _settings(excluded_categories=["cafes"])

    assert settings.effective_categories == ["restaurants"]


def test_hiding_every_category_is_rejected():
    with pytest.raises(ValidationError):
        _settings(categories=["cafes"], excluded_categories=["cafes"])


def test_unknown_excluded_category_is_rejected():
    with pytest.raises(ValidationError):
        _settings(excluded_categories=["spaceships"])


def test_planning_skips_excluded_categories(session, fake_source):
    settings = _settings(excluded_categories=["cafes"])

    ensure_plan(session, fake_source, settings)

    planned = set(session.scalars(select(DiscoveryJob.category)).all())
    assert planned == {"restaurants"}


def test_claiming_skips_queued_jobs_of_excluded_categories(session):
    now = utcnow()
    session.add_all(
        [
            DiscoveryJob(
                source="openstreetmap",
                country="DE",
                region_key="DE-BE",
                area_field="ISO3166-2",
                area_code="DE-BE",
                category="cafes",
                status=JobStatus.PENDING,
                next_run=now,
            ),
            DiscoveryJob(
                source="openstreetmap",
                country="DE",
                region_key="DE-BE",
                area_field="ISO3166-2",
                area_code="DE-BE",
                category="restaurants",
                status=JobStatus.PENDING,
                next_run=now,
            ),
        ]
    )
    session.commit()

    specs = claim_due_jobs(session, 5, now, exclude_categories=["cafes"])

    assert [spec.category for spec in specs] == ["restaurants"]
    parked = session.scalar(
        select(DiscoveryJob).where(DiscoveryJob.category == "cafes")
    )
    assert parked.status == JobStatus.PENDING


def test_discovery_cycle_never_fetches_excluded_categories(session):
    source = FakeSource()
    settings = _settings(excluded_categories=["cafes"])

    result = DiscoveryEngine(source, settings).run_cycle(session)

    assert result.jobs_run == 2  # two subdivisions, restaurants only
    assert {call.category for call in source.calls} == {"restaurants"}


def test_analysis_stats_hide_excluded_businesses(session):
    manager = LeadManager(session)
    manager.upsert(make_business("Cafe Hidden", category="cafes"))
    manager.upsert(make_business("Bistro Shown", category="restaurants"))
    session.commit()

    assert analysis_stats(session)["total_businesses"] == 2
    assert analysis_stats(session, ["cafes"])["total_businesses"] == 1


def test_hide_excluded_filters_list_queries(session):
    manager = LeadManager(session)
    manager.upsert(make_business("Cafe Hidden", category="cafes"))
    manager.upsert(make_business("Bistro Shown", category="restaurants"))
    session.commit()

    from config.settings import AppSettings

    settings = AppSettings(discovery=_settings(excluded_categories=["cafes"]))
    visible = session.scalars(hide_excluded(select(Business), settings)).all()

    assert {business.name for business in visible} == {"Bistro Shown"}
