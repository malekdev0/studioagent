"""Discovery engine tests: persistence, deduplication, failure isolation, recovery."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from database.models import Business, DiscoveryJob, JobStatus, utcnow
from discovery.engine import DiscoveryEngine
from discovery.queue import ensure_plan
from discovery.sources.base import RawBusiness
from tests.conftest import FakeSource, make_business


def _engine(source, settings, website_probe=None) -> DiscoveryEngine:
    return DiscoveryEngine(
        source=source, settings=settings, website_probe=website_probe
    )


def _job(session, region: str, category: str = "cafes") -> DiscoveryJob:
    return session.scalar(
        select(DiscoveryJob).where(
            DiscoveryJob.region_key == region, DiscoveryJob.category == category
        )
    )


def test_cycle_discovers_and_stores_real_records(session, settings):
    source = FakeSource(
        businesses={
            ("DE-BE", "cafes"): [
                make_business("Cafe Eins", source_id="node/1"),
                make_business("Cafe Zwei", source_id="node/2", city="Berlin"),
            ]
        }
    )

    result = _engine(source, settings).run_cycle(session)

    assert result.jobs_run == 4
    assert result.businesses_created == 2
    assert result.failures == []
    assert session.scalar(select(func.count(Business.id))) == 2

    job = _job(session, "DE-BE")
    assert job.status == JobStatus.DONE
    assert job.businesses_found == 2
    assert job.attempts == 0
    assert job.next_run is not None


def test_cycle_probes_the_email_domain_for_a_missing_website(session, settings):
    source = FakeSource(
        businesses={
            ("DE-BE", "cafes"): [
                make_business(
                    "Praxis Brömmer",
                    email="info@praxis-broemmer.de",
                    source_id="node/1",
                )
            ]
        }
    )
    probed: list[str] = []

    def probe(email):
        probed.append(email)
        return "https://praxis-broemmer.de"

    result = _engine(source, settings, website_probe=probe).run_cycle(session)

    assert probed == ["info@praxis-broemmer.de"]
    assert result.websites_found == 1
    business = session.scalar(select(Business))
    assert business.website == "https://praxis-broemmer.de"
    assert business.website_domain == "praxis-broemmer.de"


def test_cycle_does_not_probe_a_business_that_has_a_website(session, settings):
    source = FakeSource(
        businesses={
            ("DE-BE", "cafes"): [
                make_business(
                    "Cafe Eins",
                    email="info@cafe-eins.de",
                    website="https://cafe-eins.de",
                    source_id="node/1",
                )
            ]
        }
    )
    probed: list[str] = []

    def probe(email):
        probed.append(email)
        return None

    result = _engine(source, settings, website_probe=probe).run_cycle(session)

    assert probed == []
    assert result.websites_found == 0


def test_cycle_stops_after_the_batch_that_reaches_the_target(session, settings):
    settings = settings.model_copy(update={"max_jobs_per_cycle": 1})
    source = FakeSource(
        businesses={
            ("DE-BE", "cafes"): [make_business("Cafe Eins", source_id="node/1")],
        }
    )
    checks: list[int] = []

    def should_stop() -> bool:
        checks.append(1)
        return True

    result = _engine(source, settings).run_cycle(session, should_stop=should_stop)

    assert result.stopped_early is True
    assert result.jobs_run == 1
    assert checks == [1]
    assert "stopped as soon as the target was reached" in result.summary()


def test_cycle_skips_duplicates_across_jobs(session, settings):
    source = FakeSource(
        businesses={
            ("DE-BE", "cafes"): [make_business("Cafe Eins", source_id="node/1")],
            ("DE-BY", "cafes"): [make_business("Cafe Eins", source_id="way/2")],
        }
    )

    result = _engine(source, settings).run_cycle(session)

    assert result.businesses_created == 1
    assert result.duplicates_skipped == 1
    assert session.scalar(select(func.count(Business.id))) == 1


def test_failing_job_does_not_stop_other_jobs(session, settings):
    source = FakeSource(
        businesses={("DE-BE", "cafes"): [make_business("Cafe Eins")]},
        fail={("DE-BY", "cafes")},
    )

    result = _engine(source, settings).run_cycle(session)

    assert result.jobs_run == 3
    assert len(result.failures) == 1
    assert result.businesses_created == 1

    failed = _job(session, "DE-BY")
    assert failed.status == JobStatus.FAILED
    assert failed.attempts == 1
    assert failed.next_run is not None
    assert "simulated source failure" in (failed.error or "")


def test_malformed_records_are_rejected_without_aborting(session, settings):
    broken = RawBusiness.model_construct(
        name="   ",
        category="cafes",
        country="DE",
        city=None,
        address=None,
        phone=None,
        website=None,
        latitude=None,
        longitude=None,
        source="openstreetmap",
        source_id="node/99",
        extra={},
    )
    source = FakeSource(
        businesses={
            ("DE-BE", "cafes"): [broken, make_business("Cafe Eins", source_id="node/1")]
        }
    )

    result = _engine(source, settings).run_cycle(session)

    assert result.records_rejected == 1
    assert result.businesses_created == 1
    assert session.scalar(select(func.count(Business.id))) == 1


def test_interrupted_jobs_are_recovered_on_the_next_cycle(session, settings):
    ensure_plan(session, FakeSource(), settings)
    session.query(DiscoveryJob).update({DiscoveryJob.status: JobStatus.RUNNING})
    session.commit()

    result = _engine(FakeSource(), settings).run_cycle(session)

    assert result.recovered_jobs == 4
    remaining_running = session.scalar(
        select(func.count(DiscoveryJob.id)).where(DiscoveryJob.status == JobStatus.RUNNING)
    )
    assert remaining_running == 0


def test_cycle_revives_permanently_failed_jobs(session, settings):
    from discovery.queue import claim_due_jobs, mark_failure

    ensure_plan(session, FakeSource(), settings)
    spec = claim_due_jobs(session, limit=1)[0]
    for _ in range(settings.max_attempts):
        mark_failure(session, spec.id, "Overpass is unavailable (HTTP 502)", settings)
    assert session.get(DiscoveryJob, spec.id).next_run is None

    source = FakeSource(
        businesses={("DE-BY", "restaurants"): [make_business("Cafe Erholt")]}
    )
    result = _engine(source, settings).run_cycle(session)

    assert result.revived_jobs == 1
    assert result.jobs_run == 4
    assert result.businesses_created == 1
    refreshed = session.get(DiscoveryJob, spec.id)
    assert refreshed.status == JobStatus.DONE


def test_cycle_summary_names_the_first_failure(session, settings):
    source = FakeSource(
        businesses={}, fail={("DE-BY", "restaurants"), ("DE-BE", "cafes")}
    )

    result = _engine(source, settings).run_cycle(session)

    assert "failure(s)" in result.summary()
    assert "simulated source failure" in result.summary()


def test_contactable_cycle_filters_the_request_and_revisits_within_a_day(session, settings):
    source = FakeSource(
        businesses={("DE-BE", "cafes"): [make_business("Cafe Eins", source_id="node/1")]}
    )

    result = _engine(source, settings).run_cycle(session, contactable_only=True)

    assert result.jobs_run == 4
    assert set(source.contactable_only_calls) == {True}
    # The filtered search skipped every business without an email, so the area
    # is searched again for the normal lists sooner than usual.
    job = _job(session, "DE-BE")
    assert job.next_run is not None
    assert job.next_run <= utcnow() + timedelta(hours=24, minutes=1)


def test_cycle_with_nothing_due_is_a_noop(session, settings):
    no_plan_settings = settings.model_copy(update={"auto_build_plan": False, "max_jobs_per_cycle": 3})

    result = _engine(FakeSource(), no_plan_settings).run_cycle(session)

    assert result.jobs_run == 0
    assert result.jobs_planned == 0
    assert result.businesses_created == 0


def test_planning_failure_is_reported_but_does_not_crash(session, settings, monkeypatch):
    import discovery.engine as engine_module

    def boom(*args, **kwargs):
        raise RuntimeError("planner exploded")

    monkeypatch.setattr(engine_module, "ensure_plan", boom)

    result = _engine(FakeSource(), settings).run_cycle(session)

    assert any("planner exploded" in failure for failure in result.failures)
    assert result.jobs_run == 0


def test_cycle_keeps_claiming_batches_inside_the_search_window(session, settings):
    from discovery.sources.base import Subdivision

    source = FakeSource(
        subdivisions=[
            Subdivision(code="DE-BE", name="Berlin", level="ISO3166-2"),
            Subdivision(code="DE-BY", name="Bavaria", level="ISO3166-2"),
            Subdivision(code="DE-BW", name="Baden-Wuerttemberg", level="ISO3166-2"),
        ]
    )
    # 3 subdivisions x 2 categories = 6 due jobs, but one batch only holds 5.
    result = _engine(source, settings).run_cycle(session)

    assert result.jobs_run == 6
    assert len(source.calls) == 6


def test_cycle_stops_once_the_search_window_is_spent(session, settings, monkeypatch):
    import discovery.engine as engine_module

    clock = {"now": 0.0}

    def ticking() -> float:
        clock["now"] += 120.0
        return clock["now"]

    monkeypatch.setattr(engine_module, "_monotonic", ticking)
    source = FakeSource()

    result = _engine(source, settings.model_copy(update={"search_minutes": 2})).run_cycle(session)

    assert result.jobs_run == 0
    assert source.calls == []
