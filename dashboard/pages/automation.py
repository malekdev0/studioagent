"""Autopilot page: live progress of the loop, its history and its interval.

The whole workflow is started once, from the sidebar. This page only reports on
it: the Progress tab follows the running loop in real time (discovery, then
website inspection, then lead scoring), the Run log keeps every finished loop,
and Settings holds the single repeat interval.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from config.settings import (
    SEARCH_MINUTE_CHOICES,
    AppSettings,
    DiscoverySettings,
    SchedulerSettings,
    load_settings,
    save_settings,
)
from dashboard import cache as data_cache
from dashboard import components as ui
from dashboard.filters import excluded_categories
from database.models import (
    RUN_STATUS_FAILED,
    RUN_STATUS_INTERRUPTED,
    RUN_STATUS_SKIPPED,
    RUN_STATUS_SUCCEEDED,
    TASK_PIPELINE,
    utcnow,
)
from database.connection import session_scope
from opportunities.engine import analysis_stats
from scheduler import get_scheduler, progress
from scheduler.monitoring import latest_run, recent_runs, run_stats
from scheduler.service import STATE_PAUSED, STATE_RUNNING, STATE_STOPPED

FLASH_KEY = "scheduler_flash"

STATE_LABELS = {
    STATE_RUNNING: "Running",
    STATE_PAUSED: "Paused",
    STATE_STOPPED: "Stopped",
}
RUN_STATUS_LABELS = {
    RUN_STATUS_SUCCEEDED: "Succeeded",
    RUN_STATUS_FAILED: "Failed",
    RUN_STATUS_SKIPPED: "Skipped",
    RUN_STATUS_INTERRUPTED: "Interrupted",
    "running": "Running",
}
STEP_STATUS_LABELS = {
    progress.STEP_PENDING: "Waiting",
    progress.STEP_RUNNING: "Running",
    progress.STEP_DONE: "Done",
    progress.STEP_FAILED: "Failed",
}


def render(session: Session) -> None:
    settings = load_settings(session)
    service = get_scheduler()
    status = service.status()
    stats = run_stats(session)

    ui.page_header(
        "Autopilot",
        "One loop discovers businesses, inspects their websites and scores every lead — "
        "then repeats until you press Stop. Nothing is sent to anyone.",
    )

    flash = st.session_state.pop(FLASH_KEY, None)
    if flash:
        st.success(flash)

    _live_header()

    progress_tab, log_tab, settings_tab = st.tabs(["Progress", "Run log", "Settings"])

    with progress_tab:
        _render_progress()
    with log_tab:
        _render_run_log(session, stats)
    with settings_tab:
        _render_interval_form(session, settings, service, status)


@st.fragment(run_every=5)
def _live_header() -> None:
    """State badge and headline metrics, refreshed without a page reload.

    The scheduler changes state on its own (a loop finishes and goes back to
    waiting), so this block re-reads it every few seconds. A finished loop now
    shows "Waiting" with the next loop time instead of a stale "Running", and
    Stop shows "Stopped" straight away.
    """
    with session_scope() as session:
        settings = load_settings(session)
        stats = run_stats(session)
        analysis = analysis_stats(session, excluded_categories(settings))

    status = get_scheduler().status()
    loop = progress.current()
    pipeline_status = status.task(TASK_PIPELINE)

    if loop.is_running:
        activity = "Running"
    elif status.state == STATE_RUNNING:
        activity = "Waiting"
    else:
        activity = STATE_LABELS.get(status.state, status.state.title())

    ui.metrics(
        [
            ("Autopilot", activity, _started_hint(status.started_at)),
            (
                "Next loop",
                _next_run_text(pipeline_status),
                _interval_hint(pipeline_status, settings.scheduler.loop_interval_minutes),
            ),
            ("Businesses stored", ui.format_int(analysis["total_businesses"]), "All discovery so far"),
            ("Hot leads", ui.format_int(analysis["hot"]), f"{analysis['opportunities']} opportunities"),
            ("Loops (24 h)", ui.format_int(stats["total"]), f"{stats['failed']} failed"),
        ]
    )

    if loop.is_running:
        step = loop.current_step
        detail = f"running now: {step.label}" if step is not None else "starting the first step"
        badge = ui.live_pill("Running")
    elif status.state == STATE_STOPPED:
        badge = ui.pill("Stopped", "neutral")
        detail = "nothing is scheduled — press Start autopilot in the sidebar"
    elif status.state == STATE_PAUSED:
        badge = ui.pill("Paused", "amber")
        detail = "scheduled work is paused"
    else:
        badge = ui.pill("Waiting", "amber")
        next_run = pipeline_status.next_run if pipeline_status is not None else None
        detail = (
            f"loop finished · next loop at {next_run.strftime('%H:%M')} UTC"
            if next_run is not None
            else "loop finished · waiting for the schedule"
        )

    started = (
        f" &nbsp; <span style='color:#7d8b9d'>started {ui.format_datetime(status.started_at)}</span>"
        if status.started_at
        else ""
    )
    st.markdown(
        f"{badge} &nbsp; <span style='color:#7d8b9d;font-size:0.85rem'>{detail}</span>{started}",
        unsafe_allow_html=True,
    )


def _render_progress() -> None:
    """The Progress tab, rendered by one live fragment (see `_live_progress`)."""
    _live_progress()


@st.fragment(run_every=2)
def _live_progress() -> None:
    """Live block: percent, per-step progress and the newest recorded run.

    The whole panel, including "Last finished loop", is inside this fragment so
    it refreshes on its own. Previously the recorded run sat outside it and only
    updated when the page reloaded, which made a finished loop look stuck.
    """
    state = progress.current()
    status = get_scheduler().status()

    ui.section("Current loop", "Updated every two seconds while the loop runs")
    if state.status == progress.LOOP_IDLE:
        ui.empty_state(
            "No loop has run yet",
            "Press Start autopilot in the sidebar. Progress updates here as each step works.",
        )
        ui.section("Last finished loop", "The newest run recorded for the full loop")
        _render_last_run(status)
        return

    finished = state.finished_at if not state.is_running else utcnow()
    elapsed = _duration(state.started_at, finished).replace(" in progress", "")
    st.progress(
        state.percent / 100,
        text=f"{state.percent}% complete · {elapsed} elapsed",
    )

    current = state.current_step
    if state.is_running and current is not None:
        detail = (
            f"{current.done:,}{current.unit} of {current.total:,}{current.unit}"
            if current.total
            else "starting up"
        )
        line = f"{current.label}: {detail}" + (f" — {current.note}" if current.note else "")
        stalled = current.stalled_seconds()
        if stalled > 120:
            line += (
                f" · no new activity for {_duration_seconds(stalled)}, most likely waiting on "
                "a slow website or Overpass response; the loop resumes as soon as that "
                "request returns or times out"
            )
        ui.note(line)
    elif state.is_running:
        ui.note("The loop is running; the next step is about to start.")
    elif state.status == progress.LOOP_FAILED:
        ui.note(f"Last loop failed: {state.summary or 'no detail recorded'}")
    else:
        ui.note(f"Last loop finished: {state.summary or 'no detail recorded'}")

    ui.metrics(
        [
            (
                "Search time",
                _step_count(state, "Discovery"),
                "Of the chosen window",
            ),
            (
                "Websites checked",
                _step_count(state, "Website inspection"),
                "Of those due",
            ),
            (
                "Leads scored",
                _step_count(state, "Lead scoring"),
                "Of those due",
            ),
        ]
    )

    frame = pd.DataFrame(
        [
            {
                "Step": step.label,
                "Status": STEP_STATUS_LABELS.get(step.status, step.status.title()),
                "Done": _format_count(step, step.done),
                "Total": _format_count(step, step.total) if step.total else "—",
                "Elapsed": _step_elapsed(step),
                "Latest activity": step.note or "—",
            }
            for step in state.steps
        ]
    )
    st.dataframe(frame, use_container_width=True, hide_index=True)

    ui.section("Last finished loop", "The newest run recorded for the full loop")
    _render_last_run(status)


def _render_last_run(status) -> None:
    """The latest recorded loop, read fresh so it appears the moment a loop ends."""
    with session_scope() as session:
        last = latest_run(session, TASK_PIPELINE)
    if last is None:
        ui.empty_state(
            "No loop has finished yet",
            "Press Start autopilot in the sidebar; its first loop appears here.",
        )
        return

    ui.key_values(
        [
            ("Started", ui.format_datetime(last.started_at)),
            ("Finished", ui.format_datetime(last.finished_at)),
            ("Result", RUN_STATUS_LABELS.get(last.status, last.status.title())),
            ("Duration", _duration(last.started_at, last.finished_at)),
        ]
    )
    st.markdown(f"**{last.summary or last.error or 'No detail recorded'}**")
    st.caption(
        "Each loop stops automatically when its search window and the follow-up inspection "
        "and scoring are done, then waits for the configured interval before starting again."
    )
    loop = progress.current()
    if status.state == STATE_STOPPED:
        ui.note(
            "Autopilot is stopped. Press Start autopilot in the sidebar to run the loop again."
        )
    elif not loop.is_running:
        task = status.task(TASK_PIPELINE)
        next_run = task.next_run if task is not None else None
        ui.note(
            "Autopilot is on and waiting for the next loop"
            + (f" at {next_run.strftime('%H:%M')} UTC." if next_run is not None else ".")
        )


def _format_count(step, value: int) -> str:
    return f"{value:,}{step.unit or ''}"


def _step_elapsed(step) -> str:
    if step.started_at is None:
        return "—"
    finished = (
        step.finished_at
        if step.status in (progress.STEP_DONE, progress.STEP_FAILED)
        else utcnow()
    )
    return _duration(step.started_at, finished)


def _step_count(state, label: str) -> str:
    for step in state.steps:
        if step.label != label:
            continue
        if step.total:
            return f"{_format_count(step, step.done)} / {_format_count(step, step.total)}"
        return _format_count(step, step.done) if step.done else "—"
    return "—"


def _duration_seconds(seconds: float) -> str:
    total = int(seconds)
    if total < 60:
        return f"{total}s"
    minutes, remainder = divmod(total, 60)
    return f"{minutes}m {remainder:02d}s"


def _render_run_log(session: Session, stats: dict[str, int]) -> None:
    ui.section("Run log", "Newest first; every scheduled and interrupted run")
    st.caption(
        f"Last 24 hours: {stats['succeeded']} succeeded, {stats['failed']} failed, "
        f"{stats['skipped']} skipped, {stats['interrupted']} interrupted."
    )

    runs = recent_runs(session, limit=50)
    if not runs:
        ui.empty_state(
            "No runs yet",
            "Press Start autopilot in the sidebar and its first loop appears here.",
        )
        return

    frame = pd.DataFrame(
        [
            {
                "Started (UTC)": run.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                "Task": _task_label(run.task),
                "Trigger": "Scheduled" if run.trigger == "scheduled" else "Manual",
                "Status": RUN_STATUS_LABELS.get(run.status, run.status.title()),
                "Duration": _duration(run.started_at, run.finished_at),
                "Summary": run.summary or "",
            }
            for run in runs
        ]
    )
    st.dataframe(frame, use_container_width=True, hide_index=True, height=380)

    failures = [run for run in runs if run.status in (RUN_STATUS_FAILED, RUN_STATUS_INTERRUPTED)]
    if failures:
        with st.expander(f"Failures and interruptions ({len(failures)})", expanded=False):
            for run in failures[:20]:
                st.markdown(
                    f"**{_task_label(run.task)}** · {ui.format_datetime(run.started_at)} · "
                    f"{RUN_STATUS_LABELS.get(run.status, run.status)}  \n"
                    f"`{(run.error or run.summary or 'No detail recorded')[:600]}`"
                )


def _render_interval_form(
    session: Session, settings: AppSettings, service, status
) -> None:
    ui.section(
        "Autopilot settings",
        "How long each loop searches, and how long it waits before starting the next",
    )

    with st.form("loop_interval"):
        search_minutes = st.selectbox(
            "Search each loop for (minutes)",
            list(SEARCH_MINUTE_CHOICES),
            index=list(SEARCH_MINUTE_CHOICES).index(settings.discovery.search_minutes),
            help=(
                "Discovery keeps claiming and fetching searches for this long before the "
                "loop moves on to website inspection and lead scoring. A running search is "
                "allowed to finish its current batch, so a loop can slightly exceed it."
            ),
        )
        interval = st.number_input(
            "Repeat every (minutes)",
            min_value=1,
            max_value=10080,
            value=settings.scheduler.loop_interval_minutes,
        )
        submitted = st.form_submit_button(
            "Save settings", key="automation_save_interval", type="primary"
        )

    if submitted:
        try:
            new_discovery = DiscoverySettings(
                **settings.discovery.model_dump(), search_minutes=int(search_minutes)
            )
            new_scheduler = SchedulerSettings(loop_interval_minutes=int(interval))
        except Exception as exc:  # noqa: BLE001 - validation message
            st.error(f"Invalid setting: {exc}")
        else:
            new_settings = settings.model_copy(
                update={"scheduler": new_scheduler, "discovery": new_discovery}
            )
            save_settings(session, new_settings)
            data_cache.clear()
            message = "Settings saved."
            if status.state != STATE_STOPPED:
                try:
                    service.update_schedule(new_scheduler.intervals())
                except Exception as exc:  # noqa: BLE001
                    st.error(f"The running autopilot could not apply the new interval: {exc}")
                else:
                    message = (
                        "Settings saved and applied to the running autopilot. "
                        "The new search time starts with the next loop."
                    )
            st.session_state[FLASH_KEY] = message
            st.rerun()

    ui.note(
        "Shorter intervals mean more frequent requests to OpenStreetMap and to other "
        "people's websites. The loop is polite by default: robots.txt is respected, "
        "requests per host are rate limited, and each batch is bounded. Categories you "
        "hide on the Filters page are skipped entirely."
    )


def _task_label(task: str) -> str:
    return {
        TASK_PIPELINE: "Full loop",
        "discovery": "Discovery cycle",
        "inspection": "Website inspection",
    }.get(task, task.title())


def _duration(started: Optional[datetime], finished: Optional[datetime]) -> str:
    if started is None:
        return "—"
    if finished is None:
        return "in progress"
    seconds = max(0.0, (finished - started).total_seconds())
    if seconds < 60:
        return f"{seconds:.0f}s"
    minutes, remainder = divmod(int(seconds), 60)
    return f"{minutes}m {remainder:02d}s"


def _next_run_text(task) -> str:
    if task is None or task.next_run is None:
        return "—"
    return ui.format_datetime(task.next_run)


def _interval_hint(task, configured: int) -> str:
    if task is None or task.interval_minutes is None:
        return f"Not scheduled · configured every {configured} min"
    return f"Every {task.interval_minutes} min"


def _started_hint(started_at: Optional[datetime]) -> str:
    if started_at is None:
        return "Not started"
    return f"Since {started_at.strftime('%H:%M')} UTC"
