"""Tests for the Phase 5 background scheduler and its monitoring.

Tasks are injected, so these tests never touch the network or a real scheduler
interval: they start the scheduler, queue manual runs and wait for the recorded
outcome.
"""

from __future__ import annotations

import time
from contextlib import contextmanager

import pytest
from sqlalchemy.orm import sessionmaker

from config.settings import (
    LOOP_MODE_CUSTOM,
    LOOP_MODE_TARGET,
    AppSettings,
    InspectionSettings,
    OutreachSettings,
    SchedulerSettings,
    save_settings,
)
from database.models import (
    RUN_STATUS_FAILED,
    RUN_STATUS_INTERRUPTED,
    RUN_STATUS_RUNNING,
    RUN_STATUS_SUCCEEDED,
    SchedulerRun,
    TASK_DISCOVERY,
    TASK_INSPECTION,
    TASK_PIPELINE,
    utcnow,
)
from scheduler.monitoring import (
    finish_run,
    mark_interrupted_runs,
    recent_runs,
    run_details,
    run_stats,
    start_run,
)
from scheduler.service import (
    STATE_PAUSED,
    STATE_RUNNING,
    STATE_STOPPED,
    TASK_LABELS,
    SchedulerService,
    default_tasks,
)
from scheduler.tasks import TaskOutcome, run_inspection_batch


@pytest.fixture()
def factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def _service(factory, tasks=None) -> SchedulerService:
    return SchedulerService(
        session_factory=factory,
        tasks=tasks
        or {
            TASK_DISCOVERY: lambda: TaskOutcome("discovered 3", {"created": 3}),
            TASK_INSPECTION: lambda: TaskOutcome("inspected 2", {"sites": 2}),
        },
    )


@pytest.fixture()
def service(factory):
    service = _service(factory)
    yield service
    service.stop()


def _wait_for_finished_runs(factory, expected: int = 1, timeout: float = 10.0) -> list[SchedulerRun]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with factory() as session:
            runs = recent_runs(session, limit=20)
        if len(runs) >= expected and all(run.status != RUN_STATUS_RUNNING for run in runs):
            return runs
        time.sleep(0.02)
    raise AssertionError("the scheduled run did not finish in time")


# ------------------------------------------------------------------- lifecycle
def test_start_schedules_enabled_tasks_and_reports_state(service):
    status = service.start({TASK_DISCOVERY: 30, TASK_INSPECTION: 45})

    assert status.state == STATE_RUNNING
    assert status.started_at is not None
    discovery = status.task(TASK_DISCOVERY)
    inspection = status.task(TASK_INSPECTION)
    assert discovery is not None and inspection is not None
    assert discovery.interval_minutes == 30
    assert inspection.interval_minutes == 45
    assert discovery.next_run is not None
    minutes_ahead = (discovery.next_run - utcnow()).total_seconds() / 60
    assert 28 <= minutes_ahead <= 30.5


def test_start_only_schedules_the_requested_tasks(service):
    status = service.start({TASK_INSPECTION: 15})

    assert status.task(TASK_INSPECTION).interval_minutes == 15
    assert status.task(TASK_DISCOVERY).next_run is None
    assert status.task(TASK_DISCOVERY).interval_minutes is None


def test_start_rejects_an_empty_schedule(service):
    with pytest.raises(ValueError):
        service.start({})
    assert service.status().state == STATE_STOPPED


def test_pause_resume_and_stop(service):
    service.start({TASK_DISCOVERY: 60})

    paused = service.pause()
    assert paused.state == STATE_PAUSED
    assert service.request_run(TASK_DISCOVERY) is False

    resumed = service.resume()
    assert resumed.state == STATE_RUNNING

    stopped = service.stop()
    assert stopped.state == STATE_STOPPED
    assert stopped.started_at is None
    assert all(task.next_run is None for task in stopped.tasks)
    assert service.request_run(TASK_DISCOVERY) is False


def test_update_schedule_adds_and_removes_tasks(service):
    service.start({TASK_DISCOVERY: 30})

    status = service.update_schedule({TASK_INSPECTION: 90})

    assert status.state == STATE_RUNNING
    assert status.task(TASK_DISCOVERY).next_run is None
    assert status.task(TASK_DISCOVERY).interval_minutes is None
    assert status.task(TASK_INSPECTION).interval_minutes == 90
    assert status.task(TASK_INSPECTION).next_run is not None
    # A task that is no longer scheduled cannot be run on demand.
    assert service.request_run(TASK_DISCOVERY) is False


# ----------------------------------------------------------------------- runs
def test_run_now_records_a_successful_run(service, factory):
    service.start({TASK_DISCOVERY: 60})

    assert service.request_run(TASK_DISCOVERY) is True
    runs = _wait_for_finished_runs(factory)

    assert len(runs) == 1
    run = runs[0]
    assert run.task == TASK_DISCOVERY
    assert run.trigger == "manual"
    assert run.status == RUN_STATUS_SUCCEEDED
    assert run.summary == "discovered 3"
    assert run_details(run) == {"created": 3}
    assert run.finished_at is not None and run.finished_at >= run.started_at


def test_failing_task_is_recorded_and_the_schedule_survives(factory):
    def boom() -> TaskOutcome:
        raise RuntimeError("source unavailable")

    service = _service(factory, tasks={TASK_INSPECTION: boom})
    try:
        service.start({TASK_INSPECTION: 60})
        assert service.request_run(TASK_INSPECTION) is True

        runs = _wait_for_finished_runs(factory)

        assert runs[0].status == RUN_STATUS_FAILED
        assert runs[0].finished_at is not None
        assert "source unavailable" in (runs[0].error or "")
        assert service.status().state == STATE_RUNNING
    finally:
        service.stop()


def test_second_request_is_rejected_while_a_run_is_active(factory):
    started = time.monotonic()
    release = None
    import threading

    gate = threading.Event()

    def slow() -> TaskOutcome:
        gate.wait(5)
        return TaskOutcome("finished slowly", {"created": 1})

    service = _service(factory, tasks={TASK_DISCOVERY: slow})
    try:
        service.start({TASK_DISCOVERY: 60})
        assert service.request_run(TASK_DISCOVERY) is True

        deadline = time.monotonic() + 5
        while TASK_DISCOVERY not in service.status().active_tasks:
            assert time.monotonic() < deadline, "the run never became active"
            time.sleep(0.01)

        assert service.request_run(TASK_DISCOVERY) is False

        gate.set()
        assert service.wait_for_idle(10)
        runs = _wait_for_finished_runs(factory)
        assert [run.status for run in runs] == [RUN_STATUS_SUCCEEDED]
    finally:
        gate.set()
        service.stop()
    assert time.monotonic() - started < 30


def test_request_run_rejects_unknown_tasks(service):
    service.start({TASK_DISCOVERY: 60})
    with pytest.raises(KeyError):
        service.request_run("nonsense")


# ------------------------------------------------------------------ monitoring
def test_interrupted_runs_are_closed_and_counted(factory):
    with factory() as session:
        run_id = start_run(session, TASK_DISCOVERY, "scheduled").id

    with factory() as session:
        assert mark_interrupted_runs(session) == 1
        run = session.get(SchedulerRun, run_id)
        assert run.status == RUN_STATUS_INTERRUPTED
        assert run.finished_at is not None
        assert "Interrupted" in (run.summary or "")

    with factory() as session:
        assert mark_interrupted_runs(session) == 0


def test_starting_the_scheduler_closes_runs_left_by_a_crash(service, factory):
    with factory() as session:
        run_id = start_run(session, TASK_INSPECTION, "scheduled").id

    service.start({TASK_DISCOVERY: 60})

    with factory() as session:
        assert session.get(SchedulerRun, run_id).status == RUN_STATUS_INTERRUPTED


def test_recent_runs_are_newest_first_and_include_manual_runs(factory):
    now = utcnow()
    with factory() as session:
        first = start_run(session, TASK_DISCOVERY, "scheduled", now=now.replace(microsecond=0))
        finish_run(session, first.id, RUN_STATUS_SUCCEEDED, summary="first")
        second = start_run(
            session, TASK_INSPECTION, "manual", now=now.replace(microsecond=0)
        )
        finish_run(session, second.id, RUN_STATUS_FAILED, error="boom")

    with factory() as session:
        runs = recent_runs(session)
    assert [run.error for run in runs] == ["boom", None]
    assert runs[1].summary == "first"
    assert runs[0].trigger == "manual"


def test_run_stats_count_the_recent_window(factory):
    now = utcnow()
    with factory() as session:
        ok = start_run(session, TASK_DISCOVERY, "scheduled", now=now)
        finish_run(session, ok.id, RUN_STATUS_SUCCEEDED, summary="ok")
        failed = start_run(session, TASK_INSPECTION, "scheduled", now=now)
        finish_run(session, failed.id, RUN_STATUS_FAILED, error="nope")
        # A run outside the 24-hour window must not be counted.
        old = start_run(session, TASK_DISCOVERY, "scheduled", now=now.replace(year=now.year - 1))
        finish_run(session, old.id, RUN_STATUS_SUCCEEDED, summary="last year")

    with factory() as session:
        stats = run_stats(session, hours=24)
    assert stats["total"] == 2
    assert stats["succeeded"] == 1
    assert stats["failed"] == 1
    assert stats["interrupted"] == 0


def test_run_details_tolerate_missing_or_invalid_json(factory):
    with factory() as session:
        empty = start_run(session, TASK_DISCOVERY, "manual")
    assert run_details(empty) == {}

    with factory() as session:
        broken = start_run(session, TASK_DISCOVERY, "manual")
        broken.details = "not json"
        session.commit()
    with factory() as session:
        assert run_details(session.get(SchedulerRun, broken.id)) == {}


# -------------------------------------------------------------------- settings
def test_scheduler_settings_defaults_and_validation():
    defaults = SchedulerSettings()
    assert defaults.intervals() == {TASK_PIPELINE: 20}
    assert defaults.run_immediately is True
    assert AppSettings().scheduler.loop_interval_minutes == 20

    custom = SchedulerSettings(loop_interval_minutes=45)
    assert custom.intervals() == {TASK_PIPELINE: 45}

    with pytest.raises(ValueError):
        SchedulerSettings(loop_interval_minutes=0)
    with pytest.raises(ValueError):
        SchedulerSettings(loop_interval_minutes=20000)


# ------------------------------------------------------------------ full loop
def test_default_tasks_include_the_full_loop():
    tasks = default_tasks()

    assert TASK_PIPELINE in tasks
    assert TASK_LABELS[TASK_PIPELINE] == "Full loop"


def test_full_loop_runs_every_step_and_combines_the_results(monkeypatch):
    import scheduler.tasks as tasks_module

    calls: list[str] = []

    def step(name, summary, details):
        def runner():
            calls.append(name)
            return TaskOutcome(summary, details)

        return runner

    monkeypatch.setattr(
        tasks_module, "run_discovery_cycle", step("discovery", "discovered 2", {"businesses_created": 2})
    )
    monkeypatch.setattr(
        tasks_module, "run_inspection_batch", step("inspection", "inspected 3", {"sites_inspected": 3})
    )
    monkeypatch.setattr(
        tasks_module, "run_opportunity_analysis", step("scoring", "scored 4", {"hot_leads": 1})
    )
    monkeypatch.setattr(
        tasks_module, "run_outreach_batch", step("email", "sent 1", {"emails_sent": 1})
    )

    outcome = tasks_module.run_full_loop()

    assert calls == ["discovery", "inspection", "scoring", "email"]
    assert "Discovery: discovered 2" in outcome.summary
    assert "Website inspection: inspected 3" in outcome.summary
    assert "Lead scoring: scored 4" in outcome.summary
    assert "Email outreach: sent 1" in outcome.summary
    assert outcome.details == {
        "discovery.businesses_created": 2,
        "website_inspection.sites_inspected": 3,
        "lead_scoring.hot_leads": 1,
        "email_outreach.emails_sent": 1,
    }


def test_full_loop_continues_after_a_failed_step(monkeypatch):
    import scheduler.tasks as tasks_module

    def boom():
        raise RuntimeError("overpass unavailable")

    monkeypatch.setattr(tasks_module, "run_discovery_cycle", boom)
    monkeypatch.setattr(
        tasks_module,
        "run_inspection_batch",
        lambda: TaskOutcome("inspected 1", {"sites_inspected": 1}),
    )
    monkeypatch.setattr(
        tasks_module,
        "run_opportunity_analysis",
        lambda: TaskOutcome("scored 1", {"hot_leads": 0}),
    )
    monkeypatch.setattr(
        tasks_module,
        "run_outreach_batch",
        lambda: TaskOutcome("automatic email is off", {"emails_sent": 0}),
    )

    outcome = tasks_module.run_full_loop()

    assert "Discovery failed" in outcome.summary
    assert "overpass unavailable" in outcome.summary
    assert "Website inspection: inspected 1" in outcome.summary
    assert outcome.details == {
        "website_inspection.sites_inspected": 1,
        "lead_scoring.hot_leads": 0,
        "email_outreach.emails_sent": 0,
    }


def test_full_loop_fails_only_when_every_step_fails(monkeypatch):
    import scheduler.tasks as tasks_module

    def boom():
        raise RuntimeError("down")

    monkeypatch.setattr(tasks_module, "run_discovery_cycle", boom)
    monkeypatch.setattr(tasks_module, "run_inspection_batch", boom)
    monkeypatch.setattr(tasks_module, "run_opportunity_analysis", boom)
    monkeypatch.setattr(tasks_module, "run_outreach_batch", boom)

    with pytest.raises(RuntimeError, match="Every loop step failed"):
        tasks_module.run_full_loop()


def test_inspection_task_respects_the_disabled_setting(factory, monkeypatch):
    import scheduler.tasks as tasks_module

    @contextmanager
    def scope():
        with factory() as session:
            save_settings(
                session,
                AppSettings(inspection=InspectionSettings(enabled=False)),
            )
            yield session

    monkeypatch.setattr(tasks_module, "session_scope", scope)

    outcome = run_inspection_batch()

    assert "disabled" in outcome.summary.lower()
    assert outcome.details == {"sites_selected": 0}


def test_start_once_runs_one_loop_then_stops(factory):
    runs: list[int] = []

    def task():
        runs.append(1)
        return TaskOutcome("one loop done")

    service = SchedulerService(
        session_factory=factory, tasks={TASK_PIPELINE: task}
    )
    status = service.start({TASK_PIPELINE: 30}, repeat=False)
    assert status.state == STATE_RUNNING

    _wait_for_finished_runs(factory, 1)

    deadline = time.monotonic() + 10
    while service.state != STATE_STOPPED and time.monotonic() < deadline:
        time.sleep(0.02)
    assert service.state == STATE_STOPPED

    # Nothing repeats on a timer.
    time.sleep(0.3)
    assert len(runs) == 1
    with factory() as session:
        assert len(recent_runs(session, limit=20)) == 1


def test_update_schedule_converts_a_one_shot_into_a_schedule(factory):
    runs: list[int] = []

    def task():
        runs.append(1)
        return TaskOutcome("ran")

    service = SchedulerService(
        session_factory=factory, tasks={TASK_PIPELINE: task}
    )
    try:
        service.start({TASK_PIPELINE: 30}, repeat=False)
        status = service.update_schedule({TASK_PIPELINE: 45})
        assert status.state == STATE_RUNNING
        assert status.task(TASK_PIPELINE).interval_minutes == 45
        assert status.task(TASK_PIPELINE).next_run is not None
    finally:
        service.stop()


def test_scheduler_settings_default_to_repeating():
    assert SchedulerSettings().auto_repeat is True


def test_scheduler_settings_choose_the_loop_type():
    defaults = SchedulerSettings()
    assert defaults.loop_mode == "standard"
    assert defaults.target_emails == 100

    target = SchedulerSettings(loop_mode=LOOP_MODE_TARGET, target_emails=50)
    assert target.loop_mode == LOOP_MODE_TARGET
    assert target.target_emails == 50

    custom = SchedulerSettings(loop_mode=LOOP_MODE_CUSTOM)
    assert custom.loop_mode == LOOP_MODE_CUSTOM
    assert custom.custom_emails == 15

    with pytest.raises(ValueError):
        SchedulerSettings(loop_mode="nonsense")
    with pytest.raises(ValueError):
        SchedulerSettings(target_emails=0)
    with pytest.raises(ValueError):
        SchedulerSettings(target_emails=500)
    with pytest.raises(ValueError):
        SchedulerSettings(custom_emails=0)
    with pytest.raises(ValueError):
        SchedulerSettings(custom_emails=500)


# ----------------------------------------------------------------- target loop
def _store_target_settings(factory, target: int = 3) -> None:
    with factory() as session:
        save_settings(
            session,
            AppSettings(
                scheduler=SchedulerSettings(
                    loop_mode=LOOP_MODE_TARGET, target_emails=target
                )
            ),
        )


def _patch_target_loop(factory, monkeypatch, tasks_module, *, counts, created):
    @contextmanager
    def scope():
        with factory() as session:
            yield session

    created_iter = iter(created)
    counts_iter = iter(counts)

    def cycle(report=None, stop_when_ready=None, contactable_only=False):
        from discovery.engine import CycleResult

        return CycleResult(started_at=utcnow(), businesses_created=next(created_iter))

    monkeypatch.setattr(tasks_module, "session_scope", scope)
    monkeypatch.setattr(
        tasks_module, "_ready_to_email", lambda *args, **kwargs: next(counts_iter)
    )
    monkeypatch.setattr(tasks_module, "_run_discovery_cycle", cycle)
    monkeypatch.setattr(tasks_module, "_checkpoint", lambda reason: None)
    return cycle


def test_loop_mode_picks_the_matching_discovery_step(monkeypatch):
    import scheduler.tasks as tasks_module

    for mode in (LOOP_MODE_TARGET, LOOP_MODE_CUSTOM):
        monkeypatch.setattr(tasks_module, "_loop_mode", lambda mode=mode: mode)
        steps = dict(tasks_module._loop_steps())
        assert steps["Discovery"] is tasks_module.run_discovery_until_target

    monkeypatch.setattr(tasks_module, "_loop_mode", lambda: "standard")
    steps = dict(tasks_module._loop_steps())
    assert steps["Discovery"] is tasks_module.run_discovery_cycle


def test_custom_loop_uses_its_own_email_count():
    import scheduler.tasks as tasks_module

    custom = SchedulerSettings(loop_mode=LOOP_MODE_CUSTOM, custom_emails=15)
    assert tasks_module._target_count(custom) == 15
    assert tasks_module._is_target_loop(LOOP_MODE_CUSTOM) is True
    assert tasks_module._is_target_loop(LOOP_MODE_TARGET) is True
    assert tasks_module._is_target_loop("standard") is False

    standard = SchedulerSettings()
    assert tasks_module._target_count(standard) == 100


def test_email_allowance_respects_the_custom_cap_and_daily_limit():
    import scheduler.tasks as tasks_module

    custom = AppSettings(
        scheduler=SchedulerSettings(loop_mode=LOOP_MODE_CUSTOM, custom_emails=5),
        outreach=OutreachSettings(daily_limit=100),
    )
    assert tasks_module._email_allowance(custom, 85) == 5
    assert tasks_module._email_allowance(custom, 98) == 2
    assert tasks_module._email_allowance(custom, 100) == 0

    standard = AppSettings(outreach=OutreachSettings(daily_limit=100))
    assert tasks_module._email_allowance(standard, 85) == 15

    # The 100-loop sends at most its own 100, even when the daily limit is higher.
    hundred = AppSettings(
        scheduler=SchedulerSettings(loop_mode=LOOP_MODE_TARGET, target_emails=100),
        outreach=OutreachSettings(daily_limit=200),
    )
    assert tasks_module._email_allowance(hundred, 0) == 100


def test_target_loop_stops_when_enough_businesses_are_ready(factory, monkeypatch):
    import scheduler.tasks as tasks_module

    _store_target_settings(factory, target=3)
    calls: list[int] = []
    cycle = _patch_target_loop(
        factory, monkeypatch, tasks_module, counts=[1, 3], created=[2]
    )

    def counting_cycle(report=None, stop_when_ready=None, contactable_only=False):
        calls.append(1)
        return cycle(report, stop_when_ready=stop_when_ready)

    monkeypatch.setattr(tasks_module, "_run_discovery_cycle", counting_cycle)

    outcome = tasks_module.run_discovery_until_target()

    assert len(calls) == 1
    assert outcome.details == {
        "ready_to_email": 3,
        "target": 3,
        "search_cycles": 1,
        "businesses_created": 2,
    }
    assert outcome.summary.startswith("3 businesses without a website are ready")


def test_target_loop_stops_when_the_source_has_nothing_new(factory, monkeypatch):
    import scheduler.tasks as tasks_module

    _store_target_settings(factory, target=5)
    _patch_target_loop(
        factory, monkeypatch, tasks_module, counts=[0, 0, 0], created=[0, 0, 0]
    )

    outcome = tasks_module.run_discovery_until_target()

    assert outcome.details["search_cycles"] == 2
    assert outcome.details["ready_to_email"] == 0
    assert outcome.details["target"] == 5
    assert outcome.summary.startswith("Stopped at 0 of 5 businesses ready to email")


def test_target_loops_search_only_for_businesses_they_can_email(factory, monkeypatch):
    import scheduler.tasks as tasks_module

    seen: list[bool] = []

    def capture(report=None, stop_when_ready=None, contactable_only=False):
        from discovery.engine import CycleResult

        seen.append(contactable_only)
        return CycleResult(started_at=utcnow(), businesses_created=1)

    @contextmanager
    def scope():
        with factory() as session:
            yield session

    counts = iter([1, 3])
    monkeypatch.setattr(tasks_module, "session_scope", scope)
    monkeypatch.setattr(
        tasks_module, "_ready_to_email", lambda *args, **kwargs: next(counts)
    )
    monkeypatch.setattr(tasks_module, "_run_discovery_cycle", capture)
    monkeypatch.setattr(tasks_module, "_checkpoint", lambda reason: None)

    _store_target_settings(factory, target=3)
    tasks_module.run_discovery_until_target()

    # The filter is what makes 15 leads take minutes instead of an hour.
    assert seen == [True]


def test_target_loop_stops_when_the_ready_count_does_not_grow(factory, monkeypatch):
    import scheduler.tasks as tasks_module

    _store_target_settings(factory, target=5)
    _patch_target_loop(
        factory, monkeypatch, tasks_module, counts=[1, 1, 1], created=[50, 50, 50]
    )

    outcome = tasks_module.run_discovery_until_target()

    # Businesses that cannot be emailed are not progress towards the target.
    assert outcome.details["search_cycles"] == 2
    assert outcome.details["ready_to_email"] == 1


def test_automatic_email_skips_businesses_with_a_website(factory, monkeypatch):
    import scheduler.tasks as tasks_module
    from database.models import Business

    with factory() as session:
        save_settings(
            session,
            AppSettings(
                outreach=OutreachSettings(
                    auto_send=True,
                    smtp_host="smtp.example.com",
                    smtp_username="user",
                    smtp_password="secret",
                    sender_email="me@example.com",
                    daily_limit=50,
                )
            ),
        )
        session.add_all(
            [
                Business(
                    name="No Site",
                    name_normalized="no site",
                    email="a@no-site.de",
                    source="openstreetmap",
                    source_id="node/1",
                    status="new",
                ),
                Business(
                    name="With Site",
                    name_normalized="with site",
                    email="b@with-site.de",
                    website="https://with-site.de",
                    source="openstreetmap",
                    source_id="node/2",
                    status="new",
                ),
            ]
        )
        session.commit()

    @contextmanager
    def scope():
        with factory() as session:
            yield session

    sent: list[str] = []

    def fake_send(settings, to_email, subject, body, **kwargs):
        sent.append(to_email)

    monkeypatch.setattr(tasks_module, "session_scope", scope)
    monkeypatch.setattr(tasks_module.outreach, "send_email", fake_send)
    monkeypatch.setattr(tasks_module, "_checkpoint", lambda reason: None)

    outcome = tasks_module.run_outreach_batch()

    assert sent == ["a@no-site.de"]
    assert outcome.details == {"emails_sent": 1, "emails_failed": 0}


def test_target_loop_skips_searching_when_the_target_is_already_met(factory, monkeypatch):
    import scheduler.tasks as tasks_module

    _store_target_settings(factory, target=3)

    @contextmanager
    def scope():
        with factory() as session:
            yield session

    def cycle(report=None, stop_when_ready=None, contactable_only=False):
        raise AssertionError("the loop should not search when the target is met")

    monkeypatch.setattr(tasks_module, "session_scope", scope)
    monkeypatch.setattr(tasks_module, "_ready_to_email", lambda *args, **kwargs: 3)
    monkeypatch.setattr(tasks_module, "_run_discovery_cycle", cycle)
    monkeypatch.setattr(tasks_module, "_checkpoint", lambda reason: None)

    outcome = tasks_module.run_discovery_until_target()

    assert outcome.details["search_cycles"] == 0
    assert outcome.details["ready_to_email"] == 3
    assert outcome.summary.startswith("3 businesses without a website are ready")
