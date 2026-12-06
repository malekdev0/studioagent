"""Automation page: continuous background scheduler and its monitoring."""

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
    SchedulerRun,
    TASK_DISCOVERY,
    TASK_INSPECTION,
)
from scheduler import get_scheduler
from scheduler.monitoring import recent_runs, run_stats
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

    ui.page_header(
        "Automation",
        "Runs discovery cycles and website inspection batches on a schedule while "
        "StudioAgent is open. Nothing is sent to anyone; every run is logged below.",
    )

    flash = st.session_state.pop(FLASH_KEY, None)
    if flash:
        st.success(flash)

    ui.metrics(
        [
            ("Scheduler", STATE_LABELS.get(status.state, status.state.title()), _started_hint(status.started_at)),
            (
                "Discovery",
                _next_run_text(status.task(TASK_DISCOVERY)),
                _interval_hint(status.task(TASK_DISCOVERY), scheduler_settings.discovery_interval_minutes),
            ),
            (
                "Inspection",
                _next_run_text(status.task(TASK_INSPECTION)),
                _interval_hint(status.task(TASK_INSPECTION), scheduler_settings.inspection_interval_minutes),
            ),
            ("Runs (24 h)", ui.format_int(stats["total"]), "Scheduled and manual"),
            ("Failures (24 h)", ui.format_int(stats["failed"]), "See the log below"),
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

    controls_tab, schedule_tab, log_tab = st.tabs(["Controls", "Schedule", "Run log"])

    with controls_tab:
        _render_controls(service, status, scheduler_settings)
    with schedule_tab:
        _render_schedule_form(session, settings, service, status)
    with log_tab:
        _render_run_log(session, stats)


def _render_controls(service, status, scheduler_settings: SchedulerSettings) -> None:
    ui.section("Scheduler controls", "Pause keeps the schedule and the next run times")

    column_start, column_pause, column_stop = st.columns(3, gap="medium")

    if status.state == STATE_STOPPED:
        if column_start.button("Start scheduler", type="primary", use_container_width=True):
            try:
                service.start(
                    scheduler_settings.intervals(),
                    run_immediately=scheduler_settings.run_immediately,
                )
            except Exception as exc:  # noqa: BLE001 - show the failure
                st.error(f"The scheduler could not start: {exc}")
            else:
                st.session_state[FLASH_KEY] = "Scheduler started."
                st.rerun()
        column_pause.button("Pause", disabled=True, use_container_width=True)
        column_stop.button("Stop", disabled=True, use_container_width=True)

    elif status.state == STATE_RUNNING:
        column_start.button("Start scheduler", disabled=True, use_container_width=True)
        if column_pause.button("Pause scheduler", use_container_width=True):
            service.pause()
            st.session_state[FLASH_KEY] = "Scheduler paused. Running work finishes; nothing new starts."
            st.rerun()
        if column_stop.button("Stop scheduler", use_container_width=True):
            service.stop()
            st.session_state[FLASH_KEY] = "Scheduler stopped."
            st.rerun()

    else:  # paused
        if column_start.button("Resume scheduler", type="primary", use_container_width=True):
            service.resume()
            st.session_state[FLASH_KEY] = "Scheduler resumed."
            st.rerun()
        column_pause.button("Pause", disabled=True, use_container_width=True)
        if column_stop.button("Stop scheduler", use_container_width=True):
            service.stop()
            st.session_state[FLASH_KEY] = "Scheduler stopped."
            st.rerun()

    if status.state == STATE_STOPPED:
        ui.note(
            "Starting schedules the batches below. The first run happens immediately if "
            "\"Run a batch as soon as the scheduler starts\" is ticked, otherwise after one interval."
        )

    ui.section("Run a batch now", "One-off runs use the same tasks and are logged the same way")
    if status.state != STATE_RUNNING:
        ui.note("Resume or start the scheduler to queue an immediate run.")

    run_columns = st.columns(2, gap="medium")
    for column, (task, label) in zip(
        run_columns,
        [(TASK_DISCOVERY, "Run discovery cycle now"), (TASK_INSPECTION, "Run inspection batch now")],
    ):
        task_status = status.task(task)
        disabled = status.state != STATE_RUNNING or task_status is None or task_status.active
        if column.button(
            label,
            key=f"run_now_{task}",
            use_container_width=True,
            disabled=disabled,
        ):
            if service.request_run(task):
                st.session_state[FLASH_KEY] = f"{label.replace(' now', '')} queued."
            else:
                st.session_state[FLASH_KEY] = (
                    "That batch could not be queued: the scheduler is stopped or paused, "
                    "or the batch is already running."
                )
            st.rerun()

    ui.note(
        "Scheduled work runs inside this application process. It starts when you press Start "
        "and stops when StudioAgent is closed, so discovery never continues unobserved."
    )


def _render_schedule_form(
    session: Session, settings: AppSettings, service, status
) -> None:
    scheduler_settings = settings.scheduler

    ui.section("Schedule", "Saved to your local database")
    with st.form("scheduler_config"):
        discovery_enabled = st.checkbox(
            "Run discovery cycles automatically",
            value=scheduler_settings.discovery_enabled,
            help="Plans new search jobs when needed and runs the due ones.",
        )
        discovery_interval = st.number_input(
            "Discovery interval (minutes)",
            min_value=1,
            max_value=10080,
            value=scheduler_settings.discovery_interval_minutes,
            key="scheduler_discovery_interval",
        )
        inspection_enabled = st.checkbox(
            "Run website inspections automatically",
            value=scheduler_settings.inspection_enabled,
            help="Inspects websites that have never been checked, or that are due again.",
        )
        inspection_interval = st.number_input(
            "Inspection interval (minutes)",
            min_value=1,
            max_value=10080,
            value=scheduler_settings.inspection_interval_minutes,
            key="scheduler_inspection_interval",
        )
        run_immediately = st.checkbox(
            "Run a batch as soon as the scheduler starts",
            value=scheduler_settings.run_immediately,
            help="Otherwise the first run happens one interval after starting.",
        )
        submitted = st.form_submit_button("Save schedule", type="primary")

    if submitted:
        try:
            new_scheduler = SchedulerSettings(
                discovery_enabled=discovery_enabled,
                inspection_enabled=inspection_enabled,
                discovery_interval_minutes=int(discovery_interval),
                inspection_interval_minutes=int(inspection_interval),
                run_immediately=run_immediately,
            )
            new_settings = AppSettings(
                discovery=settings.discovery,
                inspection=settings.inspection,
                scoring=settings.scoring,
                scheduler=new_scheduler,
            )
        except Exception as exc:  # noqa: BLE001 - validation message
            st.error(f"Invalid schedule: {exc}")
        else:
            save_settings(session, new_settings)
            message = "Schedule saved."
            if status.state != STATE_STOPPED:
                try:
                    service.update_schedule(new_scheduler.intervals())
                except Exception as exc:  # noqa: BLE001
                    st.error(f"The running scheduler could not apply the new schedule: {exc}")
                else:
                    message = "Schedule saved and applied to the running scheduler."
            st.session_state[FLASH_KEY] = message
            st.rerun()

    ui.note(
        "Discovery and inspection are independent schedules. Longer intervals mean fewer "
        "requests to OpenStreetMap and to other people's websites."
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
            "Start the scheduler, or queue a batch from the Controls tab, and its result appears here.",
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
    return "Discovery cycle" if task == TASK_DISCOVERY else "Website inspection"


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
