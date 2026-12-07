"""Tests for the live autopilot progress tracker."""

from __future__ import annotations

import pytest

from scheduler import progress
from scheduler.tasks import TaskOutcome, run_full_loop


@pytest.fixture(autouse=True)
def fresh_progress():
    progress.reset()
    yield
    progress.reset()


def test_begin_reports_zero_and_lists_steps():
    progress.begin_loop(["Discovery", "Website inspection", "Lead scoring"])
    state = progress.current()

    assert state.status == progress.LOOP_RUNNING
    assert [step.label for step in state.steps] == [
        "Discovery",
        "Website inspection",
        "Lead scoring",
    ]
    assert state.percent == 0
    assert state.current_step is None


def test_step_counts_drive_the_percentage():
    progress.begin_loop(["Discovery", "Website inspection", "Lead scoring"])

    progress.start_step("Discovery")
    progress.update_step("Discovery", done=2, total=10, note="Fetched 2 of 10")
    assert progress.current().percent == 7  # a third of a step, 20% into it

    progress.finish_step("Discovery", summary="2 jobs")
    assert progress.current().percent == 33
    assert progress.current().steps[0].done == 10

    progress.start_step("Website inspection")
    progress.start_step("Lead scoring")
    progress.finish_step("Website inspection")
    progress.finish_step("Lead scoring")
    progress.finish_loop("all good")

    state = progress.current()
    assert state.status == progress.LOOP_SUCCEEDED
    assert state.percent == 100
    assert state.summary == "all good"
    assert state.finished_at is not None


def test_reporter_without_a_running_loop_is_a_no_op():
    progress.reporter("Discovery")(3, 7, "ignored")
    assert progress.current().steps == ()


def test_failed_step_is_counted_and_loop_finishes_failed():
    progress.begin_loop(["Discovery"])
    progress.finish_step("Discovery", summary="boom", failed=True)
    progress.finish_loop("failed", failed=True)

    state = progress.current()
    assert state.status == progress.LOOP_FAILED
    assert state.steps[0].status == progress.STEP_FAILED
    assert state.percent == 100


def test_run_full_loop_publishes_progress(monkeypatch):
    def first() -> TaskOutcome:
        progress.reporter("Discovery")(1, 1, "1 search")
        return TaskOutcome("discovery done", {"jobs_run": 1})

    def second() -> TaskOutcome:
        return TaskOutcome("inspection done", {"sites_inspected": 2})

    def third() -> TaskOutcome:
        return TaskOutcome("scoring done", {"leads_analyzed": 3})

    monkeypatch.setattr(
        "scheduler.tasks._loop_steps",
        lambda: (
            ("Discovery", first),
            ("Website inspection", second),
            ("Lead scoring", third),
        ),
    )

    outcome = run_full_loop()
    state = progress.current()

    assert "discovery done" in outcome.summary
    assert state.status == progress.LOOP_SUCCEEDED
    assert state.percent == 100
    assert [step.status for step in state.steps] == [progress.STEP_DONE] * 3
    assert state.steps[0].done == 1


def test_percent_never_reaches_100_while_the_loop_is_running():
    progress.begin_loop(["Discovery", "Website inspection", "Lead scoring"])
    for label in ("Discovery", "Website inspection"):
        progress.start_step(label)
        progress.update_step(label, done=5, total=5)
        progress.finish_step(label)

    progress.start_step("Lead scoring")
    progress.update_step("Lead scoring", done=9, total=9)
    state = progress.current()
    assert state.is_running
    assert state.percent == 99

    progress.finish_step("Lead scoring")
    progress.finish_loop("done")
    assert progress.current().percent == 100


def test_steps_carry_a_unit_and_track_their_last_update():
    progress.begin_loop(["Discovery"])
    progress.start_step("Discovery")
    progress.reporter("Discovery", unit="s")(30, 300, "searching")

    step = progress.current().steps[0]
    assert step.unit == "s"
    assert step.total == 300
    assert step.last_update is not None
    assert step.stalled_seconds() >= 0.0
