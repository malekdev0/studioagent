"""Discovery page: queue visibility, manual cycles and source configuration."""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from config.categories import ALL_CATEGORY_KEYS, CATEGORIES, category_label
from config.countries import COUNTRIES, country_name
from config.settings import (
    AppSettings,
    DiscoverySettings,
    load_settings,
    save_settings,
)
from dashboard import components as ui
from database.models import DiscoveryJob, JobStatus, utcnow
from discovery.engine import build_default_engine
from discovery.queue import (
    last_successful_discovery,
    next_scheduled_discovery,
    queue_stats,
    reset_failed_jobs,
)

LAST_RESULT_KEY = "discovery_last_result"


def render(session: Session) -> None:
    settings = load_settings(session)
    stats = queue_stats(session)

    ui.page_header(
        "Discovery",
        "Automated OpenStreetMap business discovery. "
        "Plans expand gradually across countries, subdivisions and industries.",
    )

    last_result = st.session_state.get(LAST_RESULT_KEY)
    if last_result:
        st.success(last_result)
        if st.button("Dismiss", key="dismiss_last_result"):
            st.session_state.pop(LAST_RESULT_KEY, None)
            st.rerun()

    ui.metrics(
        [
            ("Pending", ui.format_int(stats.get(JobStatus.PENDING, 0)), "Queued searches"),
            ("Running", ui.format_int(stats.get(JobStatus.RUNNING, 0)), "In progress now"),
            ("Completed", ui.format_int(stats.get(JobStatus.DONE, 0)), "Awaiting revisit"),
            ("Failed", ui.format_int(stats.get(JobStatus.FAILED, 0)), "Needs attention"),
            ("Total planned", ui.format_int(stats.get("total", 0)), "Whole queue"),
        ]
    )

    last_success = last_successful_discovery(session)
    next_run = next_scheduled_discovery(session)
    ui.key_values(
        [
            ("Last successful discovery", ui.format_datetime(last_success)),
            ("Next scheduled job", ui.format_datetime(next_run)),
            (
                "Countries configured",
                f"{len(settings.discovery.countries)} — {', '.join(settings.discovery.countries[:8])}"
                + ("…" if len(settings.discovery.countries) > 8 else ""),
            ),
            (
                "Categories configured",
                f"{len(settings.discovery.categories)} of {len(ALL_CATEGORY_KEYS)} available",
            ),
            ("Source", "OpenStreetMap via Overpass API"),
            (
                "Requests",
                f"max {settings.discovery.result_limit_per_job} results/job, "
                f"{settings.discovery.min_seconds_between_requests:g}s between calls",
            ),
        ]
    )

    run_tab, queue_tab, config_tab = st.tabs(["Run discovery", "Queue", "Configuration"])

    with run_tab:
        _render_run_tab(session, settings)
    with queue_tab:
        _render_queue_tab(session)
    with config_tab:
        _render_config_tab(session, settings)


def _render_run_tab(session: Session, settings: AppSettings) -> None:
    ui.section("Manual discovery cycle")
    ui.note(
        "A cycle plans new search jobs when needed, runs due jobs, stores real results and "
        "reschedules them. To run discovery, inspection and scoring together, press Start "
        "autopilot in the sidebar (or on the Automation page); a single cycle can always be "
        "started from here."
    )

    col_run, col_retry = st.columns([2, 1], gap="medium")
    with col_run:
        run = st.button(
            f"Run discovery cycle ({settings.discovery.max_jobs_per_cycle} job max)",
            type="primary",
            use_container_width=True,
        )
    with col_retry:
        retry = st.button("Retry failed jobs", use_container_width=True)

    if retry:
        count = reset_failed_jobs(session)
        st.info(f"{count} failed job(s) requeued." if count else "No failed jobs to requeue.")

    if run:
        engine = build_default_engine(settings.discovery)
        try:
            with st.spinner("Contacting OpenStreetMap and storing discovered businesses…"):
                result = engine.run_cycle(session)
        except Exception as exc:  # noqa: BLE001 - surface errors instead of crashing
            st.error(f"Discovery cycle failed: {exc}")
        else:
            message = result.summary()
            if result.jobs_planned:
                message += f" ({result.jobs_planned} new job(s) planned)"
            if result.recovered_jobs:
                message += f" ({result.recovered_jobs} interrupted job(s) recovered)"
            st.session_state[LAST_RESULT_KEY] = message
            st.rerun()
        finally:
            engine.source.close()

    running = session.scalars(
        select(DiscoveryJob).where(DiscoveryJob.status == JobStatus.RUNNING)
    ).all()
    if running:
        ui.section("Currently running", "Jobs marked running in the database")
        for job in running:
            st.markdown(
                f"{ui.pill('Running', 'accent')} &nbsp; {job.region_key} · "
                f"{category_label(job.category)} &nbsp; <span style='color:#7d8b9d'>"
                f"started {ui.format_datetime(job.last_run)}</span>",
                unsafe_allow_html=True,
            )


def _render_queue_tab(session: Session) -> None:
    ui.section("Discovery queue", "Persistent record of every planned search")

    status_filter = st.selectbox(
        "Filter by status",
        ["All", "Pending", "Running", "Completed", "Failed"],
        key="queue_status_filter",
    )
    status_map = {
        "Pending": JobStatus.PENDING,
        "Running": JobStatus.RUNNING,
        "Completed": JobStatus.DONE,
        "Failed": JobStatus.FAILED,
    }

    query = select(DiscoveryJob)
    if status_filter in status_map:
        query = query.where(DiscoveryJob.status == status_map[status_filter])
    jobs = session.scalars(
        query.order_by(DiscoveryJob.next_run.asc().nulls_last(), DiscoveryJob.id.asc()).limit(500)
    ).all()

    if not jobs:
        ui.empty_state(
            "No jobs in this view",
            "Run a discovery cycle to expand the plan across your configured countries.",
        )
        return

    frame = pd.DataFrame(
        [
            {
                "ID": job.id,
                "Country": country_name(job.country),
                "Area": job.region_name or job.region_key,
                "Industry": category_label(job.category),
                "Status": job.status.title(),
                "Attempts": job.attempts,
                "Businesses": job.businesses_found,
                "Last run (UTC)": job.last_run.strftime("%Y-%m-%d %H:%M") if job.last_run else "—",
                "Next run (UTC)": job.next_run.strftime("%Y-%m-%d %H:%M") if job.next_run else "—",
            }
            for job in jobs
        ]
    )
    st.dataframe(frame, use_container_width=True, hide_index=True, height=420)

    failed = [job for job in jobs if job.status == JobStatus.FAILED and job.error]
    if failed:
        ui.section("Failures", "Errors recorded by the engine")
        for job in failed[:20]:
            st.markdown(
                f"**{job.region_key} · {category_label(job.category)}** "
                f"({ui.format_datetime(job.last_run)})  \n`{job.error[:500]}`"
            )

    done_today = int(
        session.scalar(
            select(func.count(DiscoveryJob.id)).where(
                DiscoveryJob.status == JobStatus.DONE,
                DiscoveryJob.last_run >= datetime.combine(utcnow().date(), datetime.min.time()),
            )
        )
        or 0
    )
    st.caption(f"{done_today} job(s) completed today (UTC).")


def _render_config_tab(session: Session, settings: AppSettings) -> None:
    discovery = settings.discovery
    ui.section("Discovery configuration", "Saved to your local database")

    with st.form("discovery_config"):
        # Keep any configured code selectable even if it is not in the catalog.
        country_options = sorted(set(COUNTRIES) | set(discovery.countries))
        countries = st.multiselect(
            "Countries",
            options=country_options,
            default=discovery.countries,
            format_func=country_name,
            help="Discovery expands gradually through each country's subdivisions.",
        )
        categories = st.multiselect(
            "Industries",
            options=list(ALL_CATEGORY_KEYS),
            default=discovery.categories,
            format_func=lambda key: CATEGORIES[key].label,
        )

        col1, col2, col3 = st.columns(3)
        with col1:
            result_limit = st.number_input(
                "Results per job", min_value=5, max_value=2000, value=discovery.result_limit_per_job, step=25
            )
            max_jobs = st.number_input(
                "Jobs per cycle", min_value=1, max_value=50, value=discovery.max_jobs_per_cycle
            )
            concurrency = st.number_input(
                "Concurrent jobs", min_value=1, max_value=12, value=discovery.concurrency
            )
        with col2:
            cycle_interval = st.number_input(
                "Cycle interval (minutes)",
                min_value=1,
                max_value=10080,
                value=discovery.cycle_interval_minutes,
            )
            revisit = st.number_input(
                "Revisit completed areas (hours)",
                min_value=1,
                max_value=8760,
                value=discovery.revisit_interval_hours,
            )
            max_attempts = st.number_input(
                "Max attempts per job", min_value=1, max_value=10, value=discovery.max_attempts
            )
        with col3:
            min_interval = st.number_input(
                "Seconds between requests",
                min_value=0.0,
                max_value=60.0,
                value=float(discovery.min_seconds_between_requests),
                step=0.5,
            )
            timeout = st.number_input(
                "Request timeout (seconds)",
                min_value=10,
                max_value=600,
                value=discovery.request_timeout_seconds,
            )
            new_jobs = st.number_input(
                "New jobs planned per cycle",
                min_value=1,
                max_value=5000,
                value=discovery.max_new_jobs_per_cycle,
                step=50,
            )

        endpoint = st.text_input("Overpass endpoint", value=discovery.overpass_endpoint)
        auto_plan = st.checkbox(
            "Automatically plan new search jobs",
            value=discovery.auto_build_plan,
            help="Keeps expanding coverage without manual work.",
        )

        submitted = st.form_submit_button("Save configuration", type="primary")

    if submitted:
        try:
            new_settings = AppSettings(
                discovery=DiscoverySettings(
                    countries=countries,
                    categories=categories,
                    overpass_endpoint=endpoint,
                    request_timeout_seconds=int(timeout),
                    min_seconds_between_requests=float(min_interval),
                    result_limit_per_job=int(result_limit),
                    max_jobs_per_cycle=int(max_jobs),
                    concurrency=int(concurrency),
                    cycle_interval_minutes=int(cycle_interval),
                    revisit_interval_hours=int(revisit),
                    max_attempts=int(max_attempts),
                    auto_build_plan=auto_plan,
                    max_new_jobs_per_cycle=int(new_jobs),
                )
            )
        except Exception as exc:  # noqa: BLE001 - validation message to the user
            st.error(f"Invalid configuration: {exc}")
        else:
            save_settings(session, new_settings)
            st.success("Configuration saved.")
            st.rerun()

    ui.note(
        "Rate limits and result caps are enforced by the source adapter. OpenStreetMap data is "
        "public and attributed to its contributors (© OpenStreetMap contributors, ODbL)."
    )
