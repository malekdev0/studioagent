"""Automation page: one Start button runs the whole discovery loop.

A loop is discovery, then website inspection, then lead scoring, back to back.
Pressing Start runs the first loop immediately and repeats it on the configured
interval until Stop is pressed. Every loop is recorded in the run log.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from config.settings import AppSettings, SchedulerSettings, load_settings, save_settings
from dashboard import components as ui
from database.models import (
    RUN_STATUS_FAILED,
    RUN_STATUS_INTERRUPTED,
    RUN_STATUS_SKIPPED,
    RUN_STATUS_SUCCEEDED,
    TASK_PIPELINE,
)
from opportunities.engine import analysis_stats
from scheduler import get_scheduler
from scheduler.monitoring import latest_run, recent_runs, run_stats
from scheduler.service import STATE_PAUSED, STATE_RUNNING, STATE_STOPPED

FLASH_KEY = "scheduler_flash"

STATE_LABELS = {
    STATE_RUNNING: "Running",
    STATE_PAUSED: "Paused",
    STATE_STOPPED: "Stopped",
}
STATE_TONES = {
    STATE_RUNNING: "green",
    STATE_PAUSED: "amber",
    STATE_STOPPED: "neutral",
}
RUN_STATUS_LABELS = {
    RUN_STATUS_SUCCEEDED: "Succeeded",
    RUN_STATUS_FAILED: "Failed",
    RUN_STATUS_SKIPPED: "Skipped",
    RUN_STATUS_INTERRUPTED: "Interrupted",
    "running": "Running",
}


def render(session: Session) -> None:
    settings = load_settings(session)
    scheduler_settings = settings.scheduler
    service = get_scheduler()
    status = service.status()
    stats = run_stats(session)
    analysis = analysis_stats(session)
    last = latest_run(session, TASK_PIPELINE)

    ui.page_header(
        "Autopilot",
        "One loop discovers businesses, inspects their websites and scores every lead — "
        "then repeats until you press Stop. Nothing is sent to anyone.",
    )

    flash = st.session_state.pop(FLASH_KEY, None)
    if flash:
        st.success(flash)

    pipeline_status = status.task(TASK_PIPELINE)
    ui.metrics(
        [
            ("Autopilot", STATE_LABELS.get(status.state, status.state.title()), _started_hint(status.started_at)),
            ("Next loop", _next_run_text(pipeline_status), _interval_hint(pipeline_status, scheduler_settings.loop_interval_minutes)),
            ("Businesses stored", ui.format_int(analysis["total_businesses"]), "All discovery so far"),
            ("Hot leads", ui.format_int(analysis["hot"]), f"{analysis['opportunities']} opportunities"),
            ("Loops (24 h)", ui.format_int(stats["total"]), f"{stats['failed']} failed"),
        ]
    )

    active = ", ".join(
        task.replace("_", " ").title() for task in status.active_tasks
    )
    st.markdown(
        f"{ui.pill(STATE_LABELS.get(status.state, status.state), STATE_TONES.get(status.state, 'neutral'))}"
        + (f" &nbsp; running now: {active}" if active else "")
        + (
            f" &nbsp; <span style='color:#7d8b9d'>started {ui.format_datetime(status.started_at)}</span>"
            if status.started_at
            else ""
        ),
        unsafe_allow_html=True,
    )

    if last is not None:
        ui.note(f"Last loop ({ui.format_datetime(last.started_at)}): {last.summary or last.error or 'no detail'}")

    controls_tab, log_tab = st.tabs(["Controls", "Run log"])

    with controls_tab:
        _render_controls(service, status, scheduler_settings)
        _render_interval_form(session, settings, service, status)
    with log_tab:
        _render_run_log(session, stats)


def _render_controls(service, status, scheduler_settings: SchedulerSettings) -> None:
    ui.section("Start the loop", "Discovery → website inspection → lead scoring, repeated")

    column_start, column_pause, column_stop = st.columns(3, gap="medium")

    if status.state == STATE_STOPPED:
        if column_start.button(
            "Start autopilot", key="automation_start", type="primary", use_container_width=True
        ):
            try:
                service.start(
                    scheduler_settings.intervals(),
                    run_immediately=scheduler_settings.run_immediately,
                )
            except Exception as exc:  # noqa: BLE001 - show the failure
                st.error(f"Autopilot could not start: {exc}")
            else:
                st.session_state[FLASH_KEY] = "Autopilot started. The first loop is running now."
                st.rerun()
        column_pause.button("Pause", key="automation_pause_disabled", disabled=True, use_container_width=True)
        column_stop.button("Stop", key="automation_stop_disabled", disabled=True, use_container_width=True)

    elif status.state == STATE_RUNNING:
        column_start.button(
            "Start autopilot",
            key="automation_start_disabled",
            disabled=True,
            use_container_width=True,
        )
        if column_pause.button("Pause", key="automation_pause", use_container_width=True):
            service.pause()
            st.session_state[FLASH_KEY] = "Autopilot paused. A loop already running finishes; nothing new starts."
            st.rerun()
        if column_stop.button("Stop", key="automation_stop", use_container_width=True):
            service.stop()
            st.session_state[FLASH_KEY] = "Autopilot stopped."
            st.rerun()

    else:  # paused
        if column_start.button(
            "Resume", key="automation_resume", type="primary", use_container_width=True
        ):
            service.resume()
            st.session_state[FLASH_KEY] = "Autopilot resumed."
            st.rerun()
        column_pause.button("Pause", key="automation_pause_paused", disabled=True, use_container_width=True)
        if column_stop.button("Stop", key="automation_stop_paused", use_container_width=True):
            service.stop()
            st.session_state[FLASH_KEY] = "Autopilot stopped."
            st.rerun()

    ui.section("Run one loop now", "Useful after changing the discovery or inspection settings")
    pipeline_status = status.task(TASK_PIPELINE)
    disabled = (
        status.state != STATE_RUNNING
        or pipeline_status is None
        or pipeline_status.active
    )
    if st.button(
        "Run one loop now", key="automation_run_once", use_container_width=True, disabled=disabled
    ):
        if service.request_run(TASK_PIPELINE):
            st.session_state[FLASH_KEY] = "One loop queued."
        else:
            st.session_state[FLASH_KEY] = (
                "That loop could not be queued: autopilot is stopped or paused, "
                "or a loop is already running."
            )
        st.rerun()

    if status.state == STATE_STOPPED:
        ui.note(
            "Start runs a loop immediately and then keeps looping in the background while "
            "StudioAgent is open. Everything that happens is recorded in the run log."
        )
    else:
        ui.note(
            "Work runs inside this application process: closing StudioAgent stops the loop. "
            "No messages, emails or forms are ever sent on your behalf."
        )


def _render_interval_form(
    session: Session, settings: AppSettings, service, status
) -> None:
    ui.section("Loop interval", "How long to wait after a loop finishes before starting the next")

    with st.form("loop_interval"):
        interval = st.number_input(
            "Repeat every (minutes)",
            min_value=1,
            max_value=10080,
            value=settings.scheduler.loop_interval_minutes,
        )
        submitted = st.form_submit_button("Save interval", key="automation_save_interval", type="primary")

    if submitted:
        try:
            new_scheduler = SchedulerSettings(loop_interval_minutes=int(interval))
        except Exception as exc:  # noqa: BLE001 - validation message
            st.error(f"Invalid interval: {exc}")
        else:
            new_settings = AppSettings(
                discovery=settings.discovery,
                inspection=settings.inspection,
                scoring=settings.scoring,
                scheduler=new_scheduler,
            )
            save_settings(session, new_settings)
            message = "Interval saved."
            if status.state != STATE_STOPPED:
                try:
                    service.update_schedule(new_scheduler.intervals())
                except Exception as exc:  # noqa: BLE001
                    st.error(f"The running autopilot could not apply the new interval: {exc}")
                else:
                    message = "Interval saved and applied to the running autopilot."
            st.session_state[FLASH_KEY] = message
            st.rerun()

    ui.note(
        "Shorter intervals mean more frequent requests to OpenStreetMap and to other "
        "people's websites. The loop is polite by default: robots.txt is respected, "
        "requests per host are rate limited, and each batch is bounded."
    )


def _render_run_log(session: Session, stats: dict[str, int]) -> None:
    ui.section("Run log", "Newest first; every scheduled, manual and interrupted run")
    st.caption(
        f"Last 24 hours: {stats['succeeded']} succeeded, {stats['failed']} failed, "
        f"{stats['skipped']} skipped, {stats['interrupted']} interrupted."
    )

    runs = recent_runs(session, limit=50)
    if not runs:
        ui.empty_state(
            "No runs yet",
            "Press Start autopilot on this page and its first loop appears here.",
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


def _task_label(task: str) -> str:
    return {
        TASK_PIPELINE: "Full loop",
        "discovery": "Discovery cycle",
        "inspection": "Website inspection",
    }.get(task, task.title())


def _duration(started: Optional[datetime], finished: Optional[datetime]) -> str:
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
