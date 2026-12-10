"""Autopilot page: start the loop, follow it, read the statistics, tune it.

Everything the loop needs is here: one Start button, its live progress, the
statistics it fills, and the settings that shape the next loop. Nothing is
sent to anyone; the loop only searches OpenStreetMap, reads public web pages
and scores what it stored.
"""

from __future__ import annotations

import html
from datetime import datetime
from typing import Optional

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from config.categories import ALL_CATEGORY_KEYS, CATEGORIES
from config.countries import COUNTRIES, country_name
from config.settings import (
    LOOP_MODE_CUSTOM,
    LOOP_MODE_STANDARD,
    LOOP_MODE_TARGET,
    SEARCH_MINUTE_CHOICES,
    AppSettings,
    DiscoverySettings,
    InspectionSettings,
    SchedulerSettings,
    load_settings,
    save_settings,
)
from dashboard import cache as data_cache
from dashboard import components as ui
from dashboard.filters import excluded_categories
from database.connection import session_scope
from database.models import (
    RUN_STATUS_FAILED,
    RUN_STATUS_INTERRUPTED,
    RUN_STATUS_SKIPPED,
    RUN_STATUS_SUCCEEDED,
    TASK_PIPELINE,
    utcnow,
)
from scheduler import get_scheduler, progress
from scheduler.monitoring import latest_run, recent_runs, run_stats
from scheduler.service import STATE_PAUSED, STATE_STOPPED
from services import persistence

FLASH_KEY = "autopilot_flash"

# Only a running loop refreshes itself. An idle dashboard renders once and
# stays still, so widgets never flicker or re-draw in a loop.
REFRESH_SECONDS = 2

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
    flash = st.session_state.pop(FLASH_KEY, None)

    ui.page_header(
        "Autopilot",
        "One button runs the whole loop: search OpenStreetMap, check the websites it "
        "finds, then score the leads. The 100-loop and the custom loop keep "
        "searching until enough businesses without a website have an email, so a "
        "loop never finds more than it can send. Turn on automatic email and each "
        "loop also emails the businesses without a website that published an "
        "address.",
    )
    if flash:
        st.success(flash)

    _command_bar()

    progress_tab, stats_tab, settings_tab, log_tab = st.tabs(
        ["Progress", "Statistics", "Settings", "Run log"]
    )
    with progress_tab:
        _live_progress()
    with stats_tab:
        _render_statistics()
    with settings_tab:
        _render_settings(
            session, settings, locked=not settings.scheduler.auto_repeat
        )
    with log_tab:
        _render_run_log(session)


# ------------------------------------------------------------------- command bar
def _loop_running() -> bool:
    return progress.current().is_running


def _command_bar() -> None:
    """Start/stop and the headline numbers.

    The controls and the switches are drawn once. Only the small live blocks
    below refresh on a timer, so a running loop never redraws the whole bar.
    """
    running = _loop_running()
    with session_scope() as session:
        repeat = load_settings(session).scheduler.auto_repeat

    controls, live = st.columns([1, 2.3], gap="large")
    with controls:
        _loop_mode_controls()
        _auto_repeat_toggle()
        _auto_send_toggle()
        with session_scope() as session:
            _control_buttons(get_scheduler().status(), load_settings(session))
    with live:
        if running:
            _auto_status(repeat)
        else:
            _render_status(repeat)

    if running:
        _auto_metrics()
    else:
        _render_metrics()


def _render_status(repeat: bool) -> None:
    """The status line and the percent of the current loop."""
    state = progress.current()
    _live_status(get_scheduler().status(), state, repeat)
    if state.status != progress.LOOP_IDLE:
        st.progress(state.percent / 100, text=f"{state.percent}% of the current loop")
    else:
        st.progress(0.0, text="No loop yet — press Start autopilot")


@st.fragment(run_every=REFRESH_SECONDS)
def _auto_status(repeat: bool) -> None:
    """The live status copy; stops itself when the loop ends."""
    running = _loop_running()
    _render_status(repeat)
    if not running:
        # The loop just finished: stop auto-refreshing so the page stays still.
        st.rerun(scope="app")


def _render_metrics() -> None:
    with session_scope() as session:
        settings = load_settings(session)
        counts = data_cache.sidebar_counts(
            tuple(excluded_categories(settings)), data_cache.current_db()
        )

    ui.metrics(
        [
            ("Businesses", ui.format_int(counts["businesses"]), "Stored by discovery"),
            ("Websites checked", ui.format_int(counts["inspected"]), "Inspections stored"),
            ("Opportunities", ui.format_int(counts["opportunities"]), "Detected needs"),
            ("Hot leads", ui.format_int(counts["hot"]), "Highest scores"),
        ]
    )


@st.fragment(run_every=REFRESH_SECONDS)
def _auto_metrics() -> None:
    """Only the four numbers refresh; the page around them stays still."""
    _render_metrics()


LOOP_MODE_LABELS = {
    LOOP_MODE_STANDARD: "Standard loop",
    LOOP_MODE_TARGET: "100-loop",
    LOOP_MODE_CUSTOM: "Custom loop",
}


def _loop_mode_controls() -> None:
    """Pick the loop type, and the numbers the 100-loop and custom loop use."""
    with session_scope() as session:
        scheduler = load_settings(session).scheduler
        mode = scheduler.loop_mode
        target = scheduler.target_emails
        custom = scheduler.custom_emails

    chosen = st.radio(
        "Loop type",
        [LOOP_MODE_STANDARD, LOOP_MODE_TARGET, LOOP_MODE_CUSTOM],
        index=[LOOP_MODE_STANDARD, LOOP_MODE_TARGET, LOOP_MODE_CUSTOM].index(mode),
        format_func=lambda value: LOOP_MODE_LABELS.get(value, value),
        horizontal=True,
        key="ap_loop_mode",
        help="A standard loop runs one search cycle. The 100-loop and the custom "
        "loop keep searching until enough businesses without a website have an "
        "email, then email them: finding more than the daily limit can send is "
        "wasted work.",
    )
    new_target = target
    new_custom = custom
    if chosen == LOOP_MODE_TARGET:
        new_target = int(
            st.number_input(
                "Businesses to collect",
                min_value=1,
                max_value=200,
                value=target,
                step=10,
                key="ap_target_emails",
                help="Stop searching when this many businesses without a website "
                "and with an email address are waiting to be messaged.",
            )
        )
    elif chosen == LOOP_MODE_CUSTOM:
        new_custom = int(
            st.number_input(
                "Emails to send",
                min_value=1,
                max_value=200,
                value=custom,
                key="ap_custom_emails",
                help="This loop sends at most this many emails. Put the number you "
                "have left in today's daily limit, for example 15.",
            )
        )

    if chosen == mode and new_target == target and new_custom == custom:
        return

    with session_scope() as session:
        settings = load_settings(session)
        new_scheduler = settings.scheduler.model_copy(
            update={
                "loop_mode": chosen,
                "target_emails": new_target,
                "custom_emails": new_custom,
            }
        )
        save_settings(
            session, settings.model_copy(update={"scheduler": new_scheduler})
        )
        persistence.autosave("loop type", force=True)

    if chosen == LOOP_MODE_TARGET:
        message = (
            f"The next loop is a 100-loop: it searches until {new_target} "
            "businesses without a website are ready to email."
        )
    elif chosen == LOOP_MODE_CUSTOM:
        message = (
            f"The next loop is a custom loop: it searches until {new_custom} "
            f"businesses without a website are ready to email, then sends at "
            f"most {new_custom} email(s)."
        )
    else:
        message = "The next loop is a standard loop: one search cycle, then the rest."
    st.session_state[FLASH_KEY] = message
    st.rerun(scope="app")


def _auto_repeat_toggle() -> None:
    """The checkbox that decides whether the loop schedules itself."""
    with session_scope() as session:
        settings = load_settings(session)
        repeat = st.checkbox(
            "Repeat automatically",
            value=settings.scheduler.auto_repeat,
            key="ap_auto_repeat",
            help="Off: Start runs one loop and stops. The loop settings are "
            "disabled while it is off, so a schedule cannot conflict with a "
            "manual run.",
        )
        if repeat == settings.scheduler.auto_repeat:
            return

        new_scheduler = settings.scheduler.model_copy(update={"auto_repeat": repeat})
        new_settings = settings.model_copy(update={"scheduler": new_scheduler})
        save_settings(session, new_settings)
        if not repeat:
            scheduler = get_scheduler()
            if scheduler.status().state != STATE_STOPPED:
                # Stop future loops; a run already in progress finishes on its own.
                scheduler.stop()
        persistence.autosave("autopilot repeat", force=True)

    st.session_state[FLASH_KEY] = (
        "Autopilot repeats on its interval again."
        if repeat
        else "Automatic repetition is off: Start runs one loop and stops. "
        "Turn the checkbox back on to schedule it again."
    )
    st.rerun(scope="app")


def _auto_send_toggle() -> None:
    """The checkbox that adds email sending to the end of every loop."""
    with session_scope() as session:
        settings = load_settings(session)
        enabled = st.checkbox(
            "Email automatically",
            value=settings.outreach.auto_send,
            key="ap_auto_send",
            help="Each loop emails the businesses without a website that published "
            "an email address, with your saved template and inside the daily "
            "limit. Turn it off to email only by hand from the Outreach page.",
        )
        if enabled == settings.outreach.auto_send:
            return

        new_outreach = settings.outreach.model_copy(update={"auto_send": enabled})
        new_settings = settings.model_copy(update={"outreach": new_outreach})
        save_settings(session, new_settings)
        persistence.autosave("automatic email", force=True)

    st.session_state[FLASH_KEY] = (
        "Each loop now emails the new businesses that have an email address."
        if enabled
        else "Automatic email is off. Emails are sent only from the Outreach page."
    )
    st.rerun(scope="app")


def _control_buttons(status, settings) -> None:
    scheduler = get_scheduler()
    repeat = settings.scheduler.auto_repeat
    mode = settings.scheduler.loop_mode

    if status.state == STATE_STOPPED:
        if mode == LOOP_MODE_TARGET:
            label = "Start 100-loop" if repeat else "Run 100-loop"
        elif mode == LOOP_MODE_CUSTOM:
            label = "Start custom loop" if repeat else "Run custom loop"
        else:
            label = "Start autopilot" if repeat else "Run one loop"
        if st.button(
            label,
            key="ap_start",
            type="primary",
            use_container_width=True,
        ):
            try:
                scheduler.start(
                    settings.scheduler.intervals(),
                    run_immediately=settings.scheduler.run_immediately,
                    repeat=repeat,
                )
            except Exception as exc:  # noqa: BLE001 - surface the failure
                st.error(f"Autopilot could not start: {exc}")
            else:
                st.rerun(scope="app")
        if mode == LOOP_MODE_TARGET:
            count = settings.scheduler.target_emails
            caption = (
                f"Searches until {count} businesses without a website are ready "
                "to email, then inspects, scores and emails them."
            )
        elif mode == LOOP_MODE_CUSTOM:
            count = settings.scheduler.custom_emails
            caption = (
                f"Searches until {count} businesses without a website are ready "
                f"to email, then inspects, scores and sends at most {count} "
                "email(s)."
            )
        else:
            caption = None
        if caption is not None:
            st.caption(
                caption
                + (" Repeats on its interval." if repeat else " Runs once, then stops.")
            )
        else:
            st.caption(
                "Runs the full loop, then repeats on its interval."
                if repeat
                else "Runs one loop now, then stops. Nothing repeats on its own."
            )
        return

    if status.state == STATE_PAUSED:
        if st.button(
            "Resume autopilot",
            key="ap_resume",
            type="primary",
            use_container_width=True,
        ):
            scheduler.resume()
            st.rerun(scope="app")

    if st.button("Stop autopilot", key="ap_stop", use_container_width=True):
        scheduler.stop()
        st.rerun(scope="app")

    st.caption(
        f"Every {settings.scheduler.loop_interval_minutes} min · "
        f"{settings.discovery.search_minutes} min searching"
    )


def _live_status(status, state, repeat: bool = True) -> None:
    if state.is_running:
        badge = ui.live_pill("Running")
        step = state.current_step
        if step is not None:
            detail = f"{step.label}"
            if step.total:
                detail += f" · {step.done:,} / {step.total:,}"
        else:
            detail = "starting the first step"
    elif status.state == STATE_STOPPED:
        badge = ui.pill("Stopped", "neutral")
        detail = "press Start autopilot to run the loop"
    elif status.state == STATE_PAUSED:
        badge = ui.pill("Paused", "amber")
        detail = "scheduled work is paused"
    elif not repeat:
        badge = ui.pill("Waiting", "amber")
        detail = "automatic repetition is off · press Run one loop"
    else:
        badge = ui.pill("Waiting", "amber")
        task = status.task(TASK_PIPELINE)
        next_run = task.next_run if task is not None else None
        detail = (
            f"loop finished · next loop at {next_run.strftime('%H:%M')} UTC"
            if next_run is not None
            else "loop finished · waiting for the schedule"
        )

    st.markdown(
        f"{badge} <span style='color:#93a3b5;font-size:0.88rem'>{detail}</span>",
        unsafe_allow_html=True,
    )


# ------------------------------------------------------------------- progress
def _live_progress() -> None:
    """Current loop progress, live only while a loop runs."""
    if _loop_running():
        _auto_progress()
    else:
        _render_progress()

    ui.section("Last finished loop", "The newest recorded loop")
    _render_last_run(get_scheduler().status())


@st.fragment(run_every=REFRESH_SECONDS)
def _auto_progress() -> None:
    """The live copy, refreshed in place while the loop runs."""
    running = _loop_running()
    _render_progress()
    if not running:
        # The loop just finished: stop auto-refreshing so the page stays still.
        st.rerun(scope="app")


def _render_progress() -> None:
    state = progress.current()

    ui.section("Current loop", "Refreshes while the loop runs, then stays still")
    if state.status == progress.LOOP_IDLE:
        ui.empty_state(
            "No loop has run yet",
            "Press Start autopilot above. Progress updates here as each step works.",
        )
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
                f" · no new activity for {_duration_seconds(stalled)}, most likely waiting "
                "on a slow website or Overpass response; the loop resumes as soon as that "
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
            ("Search time", _step_count(state, "Discovery"), "Of the chosen window"),
            ("Websites checked", _step_count(state, "Website inspection"), "Of those due"),
            ("Leads scored", _step_count(state, "Lead scoring"), "Of those due"),
        ]
    )

    _render_steps_table(state)


def _render_steps_table(state) -> None:
    """The step table as plain HTML, so a refresh never redraws a dataframe."""
    rows = "".join(
        "<tr>"
        f"<td>{html.escape(step.label)}</td>"
        f"<td>{html.escape(STEP_STATUS_LABELS.get(step.status, step.status.title()))}</td>"
        f"<td class='num'>{html.escape(_format_count(step, step.done))}</td>"
        f"<td class='num'>{html.escape(_format_count(step, step.total) if step.total else '—')}</td>"
        f"<td class='num'>{html.escape(_step_elapsed(step))}</td>"
        f"<td>{html.escape(step.note or '—')}</td>"
        "</tr>"
        for step in state.steps
    )
    st.markdown(
        "<div class='sa-table-wrap'><table class='sa-table'><thead><tr>"
        "<th>Step</th><th>Status</th><th>Done</th><th>Total</th>"
        "<th>Elapsed</th><th>Latest activity</th>"
        "</tr></thead><tbody>" + rows + "</tbody></table></div>",
        unsafe_allow_html=True,
    )


def _render_last_run(status) -> None:
    with session_scope() as session:
        last = latest_run(session, TASK_PIPELINE)
        repeat = load_settings(session).scheduler.auto_repeat
    if last is None:
        ui.empty_state(
            "No loop has finished yet",
            "Press Start autopilot above; its first loop appears here.",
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

    loop = progress.current()
    if status.state == STATE_STOPPED:
        ui.note("Autopilot is stopped. Press Start autopilot above to run the loop again.")
    elif not repeat:
        ui.note(
            "Automatic repetition is off. Press Run one loop above to run it again."
        )
    elif not loop.is_running:
        task = status.task(TASK_PIPELINE)
        next_run = task.next_run if task is not None else None
        ui.note(
            "Autopilot is on and waiting for the next loop"
            + (f" at {next_run.strftime('%H:%M')} UTC." if next_run is not None else ".")
        )


# ------------------------------------------------------------------ statistics
def _render_statistics() -> None:
    with session_scope() as session:
        settings = load_settings(session)
        hidden = tuple(excluded_categories(settings))
        counts = data_cache.database_counts(hidden, data_cache.current_db())
        snapshot = data_cache.overview_snapshot(hidden, data_cache.current_db())
        stats = run_stats(session)

    ui.section("Statistics", "Calculated from the local database — nothing is simulated")
    ui.metrics(
        [
            ("Businesses stored", ui.format_int(counts["total"]), "All sources"),
            (
                "With a website",
                ui.format_int(counts["with_website"]),
                "Listed by the source",
            ),
            ("Sites checked", ui.format_int(counts["inspected"]), "Inspection stored"),
            ("Opportunities", ui.format_int(counts["opportunities"]), "Detected needs"),
            ("Hot leads", ui.format_int(counts["hot"]), "Highest scores"),
            ("Average score", str(counts["average_score"]), "Out of 100"),
        ]
    )
    st.caption(
        f"Last 24 hours: {stats['succeeded']} succeeded · {stats['failed']} failed · "
        f"{stats['skipped']} skipped · {stats['interrupted']} interrupted."
    )

    left, right = st.columns(2, gap="large")
    with left:
        ui.section("Businesses by country", "Top 10 of all stored records")
        frame = pd.DataFrame(snapshot["by_country"])
        if frame.empty:
            ui.empty_state("No country data", "The source did not provide a country.")
        else:
            st.bar_chart(frame.set_index("Country"), color="#7c8cff", height=280)

    with right:
        ui.section("Businesses by industry", "Top 10 categories")
        frame = pd.DataFrame(snapshot["by_industry"])
        if frame.empty:
            ui.empty_state("No industry data", "Categories are assigned during discovery.")
        else:
            st.bar_chart(frame.set_index("Industry"), color="#38e0c8", height=280)

    ui.section("Discovery activity", "Businesses stored per day over the last 30 days")
    activity = pd.DataFrame(snapshot["activity"])
    if activity.empty:
        ui.empty_state("No activity yet", "The chart fills as loops store businesses.")
    else:
        activity["Date"] = pd.to_datetime(activity["Date"])
        st.line_chart(activity.set_index("Date"), color="#38e0c8", height=240)


# -------------------------------------------------------------------- settings
def _render_settings(
    session: Session, settings: AppSettings, locked: bool = False
) -> None:
    discovery, inspection = settings.discovery, settings.inspection

    ui.section(
        "Settings",
        "Saved to the local database and applied from the next loop",
    )
    if locked:
        st.caption(
            "Automatic repetition is off, so the loop settings are disabled: a manual "
            "run must not disagree with a schedule. Tick Repeat automatically above to "
            "change them."
        )

    with st.form("autopilot_settings"):
        country_options = sorted(set(COUNTRIES) | set(discovery.countries))
        countries = st.multiselect(
            "Countries",
            options=country_options,
            default=discovery.countries,
            format_func=country_name,
            help="Discovery expands gradually through each country's subdivisions.",
            disabled=locked,
        )
        categories = st.multiselect(
            "Industries",
            options=list(ALL_CATEGORY_KEYS),
            default=discovery.categories,
            format_func=lambda key: CATEGORIES[key].label,
            disabled=locked,
        )

        col1, col2 = st.columns(2)
        with col1:
            search_minutes = st.selectbox(
                "Search each loop for (minutes)",
                list(SEARCH_MINUTE_CHOICES),
                index=list(SEARCH_MINUTE_CHOICES).index(discovery.search_minutes),
                help="A running search finishes its current batch, so a loop can "
                "slightly exceed this window.",
                disabled=locked,
            )
        with col2:
            interval = st.number_input(
                "Repeat every (minutes)",
                min_value=1,
                max_value=10080,
                value=settings.scheduler.loop_interval_minutes,
                disabled=locked,
            )

        with st.expander("Advanced settings", expanded=False):
            col3, col4, col5 = st.columns(3)
            with col3:
                result_limit = st.number_input(
                    "Results per search",
                    min_value=5,
                    max_value=2000,
                    value=discovery.result_limit_per_job,
                    step=25,
                    disabled=locked,
                )
                min_interval = st.number_input(
                    "Seconds between requests",
                    min_value=0.0,
                    max_value=60.0,
                    value=float(discovery.min_seconds_between_requests),
                    step=0.5,
                    disabled=locked,
                )
            with col4:
                max_jobs = st.number_input(
                    "Searches per cycle",
                    min_value=1,
                    max_value=50,
                    value=discovery.max_jobs_per_cycle,
                    disabled=locked,
                )
                timeout = st.number_input(
                    "Request timeout (seconds)",
                    min_value=10,
                    max_value=600,
                    value=discovery.request_timeout_seconds,
                    disabled=locked,
                )
            with col5:
                concurrency = st.number_input(
                    "Concurrent searches",
                    min_value=1,
                    max_value=12,
                    value=discovery.concurrency,
                    disabled=locked,
                )
                max_sites = st.number_input(
                    "Websites checked per loop",
                    min_value=1,
                    max_value=100,
                    value=inspection.max_sites_per_run,
                    disabled=locked,
                )

            col6, col7 = st.columns(2)
            with col6:
                auto_plan = st.checkbox(
                    "Plan new searches automatically",
                    value=discovery.auto_build_plan,
                    disabled=locked,
                )
            with col7:
                inspect_sites = st.checkbox(
                    "Check websites",
                    value=inspection.enabled,
                    disabled=locked,
                )

        submitted = st.form_submit_button(
            "Save settings", type="primary", disabled=locked
        )

    if submitted:
        try:
            new_discovery = DiscoverySettings(
                **{
                    **discovery.model_dump(),
                    "countries": countries,
                    "categories": categories,
                    "search_minutes": int(search_minutes),
                    "result_limit_per_job": int(result_limit),
                    "max_jobs_per_cycle": int(max_jobs),
                    "concurrency": int(concurrency),
                    "min_seconds_between_requests": float(min_interval),
                    "request_timeout_seconds": int(timeout),
                    "auto_build_plan": auto_plan,
                }
            )
            new_inspection = InspectionSettings(
                **{
                    **inspection.model_dump(),
                    "enabled": inspect_sites,
                    "max_sites_per_run": int(max_sites),
                }
            )
            new_scheduler = SchedulerSettings(
                loop_interval_minutes=int(interval),
                run_immediately=settings.scheduler.run_immediately,
                auto_repeat=settings.scheduler.auto_repeat,
                loop_mode=settings.scheduler.loop_mode,
                target_emails=settings.scheduler.target_emails,
                custom_emails=settings.scheduler.custom_emails,
            )
            new_settings = AppSettings(
                discovery=new_discovery,
                inspection=new_inspection,
                scoring=settings.scoring,
                scheduler=new_scheduler,
            )
        except Exception as exc:  # noqa: BLE001 - validation message to the user
            st.error(f"Invalid settings: {exc}")
            return

        save_settings(session, new_settings)
        data_cache.clear()
        persistence.autosave("settings", force=True)

        message = "Settings saved. The search time applies from the next loop."
        if get_scheduler().status().state != STATE_STOPPED:
            try:
                get_scheduler().update_schedule(new_scheduler.intervals())
            except Exception as exc:  # noqa: BLE001 - running autopilot problem
                st.error(f"The running autopilot could not apply the new interval: {exc}")
            else:
                message = (
                    "Settings saved and applied to the running autopilot. "
                    "The new search time starts with the next loop."
                )

        st.session_state[FLASH_KEY] = message
        st.rerun()

    ui.note(
        "Discovery stores public OpenStreetMap data (© OpenStreetMap contributors, ODbL). "
        "Website checks respect robots.txt and rate limits. To hide whole industries, use "
        "the category filter on the Database page."
    )


# --------------------------------------------------------------------- run log
def _render_run_log(session: Session) -> None:
    stats = run_stats(session)
    ui.section("Run log", "Newest first; every scheduled and interrupted loop")
    st.caption(
        f"Last 24 hours: {stats['succeeded']} succeeded, {stats['failed']} failed, "
        f"{stats['skipped']} skipped, {stats['interrupted']} interrupted."
    )

    runs = recent_runs(session, limit=50)
    if not runs:
        ui.empty_state(
            "No runs yet",
            "Press Start autopilot above and its first loop appears here.",
        )
        return

    frame = pd.DataFrame(
        [
            {
                "Started (UTC)": run.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                "Trigger": "Scheduled" if run.trigger == "scheduled" else "Manual",
                "Status": RUN_STATUS_LABELS.get(run.status, run.status.title()),
                "Duration": _duration(run.started_at, run.finished_at),
                "Summary": run.summary or "",
            }
            for run in runs
        ]
    )
    st.dataframe(frame, use_container_width=True, hide_index=True, height=360)

    failures = [
        run for run in runs if run.status in (RUN_STATUS_FAILED, RUN_STATUS_INTERRUPTED)
    ]
    if failures:
        with st.expander(f"Failures and interruptions ({len(failures)})", expanded=False):
            for run in failures[:20]:
                st.markdown(
                    f"**{ui.format_datetime(run.started_at)}** · "
                    f"{RUN_STATUS_LABELS.get(run.status, run.status)}  \n"
                    f"`{(run.error or run.summary or 'No detail recorded')[:600]}`"
                )


# ---------------------------------------------------------------------- helpers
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
