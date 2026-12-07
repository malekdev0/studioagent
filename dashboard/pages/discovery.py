"""Discovery page: queue visibility and source configuration.

Discovery itself runs as the first step of the autopilot loop, so this page has
no run button: it shows what is queued and lets you tune the source.
"""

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
from dashboard import cache as data_cache
from dashboard import components as ui
from database.models import DiscoveryJob, JobStatus, utcnow
from discovery.queue import (
    last_successful_discovery,
    next_scheduled_discovery,
    queue_stats,
)


def render(session: Session) -> None:
    settings = load_settings(session)
    stats = queue_stats(session)

    ui.page_header(
        "Discovery",
        "Automated OpenStreetMap business discovery. "
        "Plans expand gradually across countries, subdivisions and industries.",
    )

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
                f"{len(settings.discovery.effective_categories)} active of "
                f"{len(ALL_CATEGORY_KEYS)} available"
                + (
                    f" · {len(settings.discovery.excluded_categories)} hidden by filter"
                    if settings.discovery.excluded_categories
                    else ""
                ),
            ),
            (
                "Source",
                f"OpenStreetMap via Overpass API · {len(settings.discovery.effective_overpass_endpoints)} "
                "endpoint(s) with automatic failover",
            ),
            (
                "Requests",
                f"max {settings.discovery.result_limit_per_job} results/job, "
                f"{settings.discovery.min_seconds_between_requests:g}s between calls",
            ),
        ]
    )

    queue_tab, config_tab = st.tabs(["Queue", "Configuration"])

    with queue_tab:
        _render_queue_tab(session)
    with config_tab:
        _render_config_tab(session, settings)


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
        query.order_by(DiscoveryJob.next_run.asc().nulls_last(), DiscoveryJob.id.asc()).limit(300)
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
        if discovery.excluded_categories:
            st.caption(
                f"{len(discovery.excluded_categories)} of these are hidden on the Filters "
                "page and will not be searched, inspected or scored."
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

        endpoint = st.text_input(
            "Overpass endpoint",
            value=discovery.overpass_endpoint,
            help=(
                "The primary server. When it is at capacity the fallback endpoints are "
                "tried automatically, so a busy Overpass instance never stops discovery."
            ),
        )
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
                    excluded_categories=discovery.excluded_categories,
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
            data_cache.clear()
            st.success("Configuration saved.")
            st.rerun()

    ui.note(
        "Rate limits and result caps are enforced by the source adapter. OpenStreetMap data is "
        "public and attributed to its contributors (© OpenStreetMap contributors, ODbL)."
    )
