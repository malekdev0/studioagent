"""Websites page: run inspections, review findings and tune the inspector."""

from __future__ import annotations

import html
import json
from typing import Optional

import pandas as pd
import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from config.settings import (
    AppSettings,
    InspectionSettings,
    load_settings,
    save_settings,
)
from dashboard import components as ui
from database.models import Business, WebsiteInspection
from inspection.service import (
    WebsiteInspectionService,
    inspection_stats,
    latest_inspection_ranked_subquery,
)
from inspection.website_checker import STATUS_LABELS, WebsiteChecker

LAST_RESULT_KEY = "inspection_last_result"

FLAG_COLUMNS = [
    ("https_enabled", "HTTPS"),
    ("mobile_indicators", "Mobile"),
    ("contact_page_found", "Contact page"),
    ("booking_found", "Booking"),
    ("ordering_found", "Ordering"),
    ("ecommerce_found", "Online shop"),
]


def render(session: Session) -> None:
    settings = load_settings(session)
    stats = inspection_stats(session)

    ui.page_header(
        "Websites",
        "Automatic inspection of the websites listed by sources. "
        "Pages are fetched politely, robots.txt is respected, and nobody is contacted.",
    )

    last_result = st.session_state.get(LAST_RESULT_KEY)
    if last_result:
        st.success(last_result)
        if st.button("Dismiss", key="dismiss_last_inspection"):
            st.session_state.pop(LAST_RESULT_KEY, None)
            st.rerun()

    ui.metrics(
        [
            ("With a website", ui.format_int(stats["with_website"]), "Listed by the source"),
            ("Inspected", ui.format_int(stats["inspected"]), "Has a stored inspection"),
            ("Not inspected yet", ui.format_int(stats["never_inspected"]), "Waiting in the queue"),
            ("Unreachable", ui.format_int(stats["failed"]), "Errors and invalid URLs"),
            ("Blocked", ui.format_int(stats["blocked"]), "Disallowed by robots.txt"),
        ]
    )

    run_tab, results_tab, settings_tab = st.tabs(
        ["Run inspection", "Results", "Inspection settings"]
    )
    with run_tab:
        _render_run_tab(session, settings, stats)
    with results_tab:
        _render_results_tab(session)
    with settings_tab:
        _render_settings_tab(session, settings)


def _render_run_tab(
    session: Session, settings: AppSettings, stats: dict[str, int]
) -> None:
    inspection = settings.inspection
    ui.section("Manual inspection batch")
    ui.note(
        "Each batch inspects websites that have never been checked, or that are due again "
        f"({inspection.revisit_after_days} days after a successful check, "
        f"{inspection.retry_after_hours} hours after a failure). "
        "One homepage plus an optional contact page are read; same-site links are checked "
        "for errors. Nothing is submitted, and no messages are sent."
    )

    if not inspection.enabled:
        st.warning("Website inspection is disabled in the inspection settings.")
        return

    col_run, col_force = st.columns([2, 1], gap="medium")
    with col_run:
        run = st.button(
            f"Inspect up to {inspection.max_sites_per_run} website(s)",
            type="primary",
            use_container_width=True,
            disabled=stats["never_inspected"] == 0,
        )
    with col_force:
        force = st.checkbox(
            "Re-inspect even if recent",
            value=False,
            help="Ignore the revisit and retry windows for this batch.",
        )

    if stats["never_inspected"] == 0:
        st.caption(
            "Every business with a listed website has been inspected. Use "
            "\"Re-inspect even if recent\" to refresh the results."
        )

    if run:
        checker = WebsiteChecker(inspection)
        service = WebsiteInspectionService(checker, inspection)
        try:
            with st.spinner("Fetching and analysing websites…"):
                result = service.run(session, force=force)
        except Exception as exc:  # noqa: BLE001 - surface errors instead of crashing
            st.error(f"Inspection batch failed: {exc}")
        else:
            if result.sites_selected == 0:
                st.info("No websites were due for inspection.")
            else:
                message = result.summary()
                if result.failures:
                    message += f" ({len(result.failures)} site(s) could not be inspected)"
                st.session_state[LAST_RESULT_KEY] = message
                st.rerun()
        finally:
            service.close()

    due = stats["never_inspected"]
    if due:
        ui.key_values([("Websites waiting for a first inspection", f"{due:,}")])


def _render_results_tab(session: Session) -> None:
    ui.section("Inspection results", "The newest inspection per business")

    latest = latest_inspection_ranked_subquery()
    rows = session.execute(
        select(Business, WebsiteInspection)
        .join(latest, latest.c.business_id == Business.id)
        .join(WebsiteInspection, WebsiteInspection.id == latest.c.inspection_id)
        .order_by(WebsiteInspection.inspected_at.desc())
        .limit(500)
    ).all()

    if not rows:
        ui.empty_state(
            "No inspections stored",
            "Run an inspection batch to analyse the websites collected by discovery.",
        )
        return

    status_filter = st.selectbox(
        "Filter by result",
        ["All"] + list(STATUS_LABELS.values()),
        key="inspection_status_filter",
    )
    label_to_status = {label: status for status, label in STATUS_LABELS.items()}
    if status_filter != "All":
        wanted = label_to_status.get(status_filter)
        rows = [(business, inspection) for business, inspection in rows if inspection.status == wanted]

    if not rows:
        ui.empty_state("Nothing in this view", "No inspection matches the selected result.")
        return

    frame = pd.DataFrame(
        [
            {
                "id": inspection.id,
                "Business": business.name,
                "Website": business.website or "Not listed",
                "Result": STATUS_LABELS.get(inspection.status, inspection.status),
                "HTTPS": _flag_text(inspection.https_enabled),
                "Mobile": _flag_text(inspection.mobile_indicators),
                "Contact page": _flag_text(inspection.contact_page_found),
                "Booking": _flag_text(inspection.booking_found),
                "Ordering": _flag_text(inspection.ordering_found),
                "Online shop": _flag_text(inspection.ecommerce_found),
                "Broken links": inspection.broken_links if inspection.broken_links is not None else "—",
                "Inspected (UTC)": inspection.inspected_at.strftime("%Y-%m-%d %H:%M"),
            }
            for business, inspection in rows
        ]
    )
    st.caption(
        '"—" means the check did not run (for example an unreachable or blocked site), '
        "never that the feature is absent."
    )

    selected_id: Optional[int] = None
    try:
        event = st.dataframe(
            frame.drop(columns=["id"]),
            use_container_width=True,
            hide_index=True,
            height=min(560, 80 + 35 * len(frame)),
            on_select="rerun",
            selection_mode="single-row",
            key="inspection_table",
            column_config={
                "Website": st.column_config.TextColumn(width="medium"),
                "Inspected (UTC)": st.column_config.TextColumn(width="small"),
            },
        )
        selected_rows = event.selection.rows if event and event.selection else []
        if selected_rows:
            selected_id = int(frame.iloc[selected_rows[0]]["id"])
    except Exception:  # noqa: BLE001 - older Streamlit versions lack selection events
        st.dataframe(frame.drop(columns=["id"]), use_container_width=True, hide_index=True)

    if selected_id is None:
        ui.note("Select a row to see the evidence behind each finding.")
        return

    inspection = session.get(WebsiteInspection, selected_id)
    if inspection is not None:
        business = session.get(Business, inspection.business_id)
        _render_inspection_detail(business, inspection)


def _render_inspection_detail(business: Optional[Business], inspection: WebsiteInspection) -> None:
    ui.section("Inspection evidence", "Every finding below comes from the page content")

    if business is not None:
        st.markdown(f"### {html.escape(business.name)}")
        if business.website:
            st.markdown(f"[{html.escape(business.website)}]({business.website})")

    try:
        details = json.loads(inspection.inspection_details or "{}")
    except json.JSONDecodeError:
        details = {}

    ui.key_values(
        [
            ("Result", STATUS_LABELS.get(inspection.status, inspection.status)),
            ("HTTP status", str(inspection.http_status or details.get("http_status") or "—")),
            ("Final URL", str(details.get("final_url") or "—")),
            ("Page title", str(details.get("page_title") or "—")),
            ("Pages read", str(details.get("pages_checked") or "—")),
            ("robots.txt", str(details.get("robots_policy") or "—")),
            ("Crawl delay", f"{details['crawl_delay']}s" if details.get("crawl_delay") else "—"),
            ("Error", str(details.get("error") or "—")),
            ("Inspected", ui.format_datetime(inspection.inspected_at)),
        ]
    )

    flags = [
        (label, getattr(inspection, field_name))
        for field_name, label in FLAG_COLUMNS
    ]
    st.markdown(
        " ".join(
            ui.pill(f"{label}: {_flag_text(value)}", _flag_tone(value))
            for label, value in flags
        ),
        unsafe_allow_html=True,
    )

    for title, key in (
        ("Booking evidence", "booking_evidence"),
        ("Ordering evidence", "ordering_evidence"),
        ("Online shop evidence", "ecommerce_evidence"),
    ):
        evidence = details.get(key) or []
        if evidence:
            st.markdown(f"**{title}**")
            for item in evidence:
                st.markdown(f"- {html.escape(str(item))}")

    checked = details.get("checked_links") or []
    if checked:
        st.markdown("**Links checked**")
        frame = pd.DataFrame(
            [
                {
                    "URL": item.get("url"),
                    "Status": item.get("status") or "—",
                    "Problem": item.get("error") or ("" if item.get("ok") else "HTTP error"),
                }
                for item in checked
            ]
        )
        st.dataframe(frame, use_container_width=True, hide_index=True)


def _render_settings_tab(session: Session, settings: AppSettings) -> None:
    inspection = settings.inspection
    ui.section("Inspection settings", "Saved to your local database")

    with st.form("inspection_config"):
        enabled = st.checkbox("Enable website inspection", value=inspection.enabled)
        respect_robots = st.checkbox(
            "Respect robots.txt",
            value=inspection.respect_robots_txt,
            help="Strongly recommended: disallowed pages are skipped, never fetched.",
        )

        col1, col2, col3 = st.columns(3)
        with col1:
            timeout = st.number_input(
                "Request timeout (seconds)",
                min_value=5,
                max_value=120,
                value=inspection.request_timeout_seconds,
            )
            max_pages = st.number_input(
                "Pages per website",
                min_value=1,
                max_value=10,
                value=inspection.max_pages_per_site,
                help="The homepage plus at most one contact page are read.",
            )
            max_links = st.number_input(
                "Links checked per website",
                min_value=0,
                max_value=50,
                value=inspection.max_links_to_check,
            )
        with col2:
            batch_size = st.number_input(
                "Websites per batch",
                min_value=1,
                max_value=100,
                value=inspection.max_sites_per_run,
            )
            concurrency = st.number_input(
                "Concurrent websites",
                min_value=1,
                max_value=12,
                value=inspection.concurrency,
            )
            min_interval = st.number_input(
                "Seconds between requests (per host)",
                min_value=0.0,
                max_value=60.0,
                value=float(inspection.min_seconds_between_requests),
                step=0.5,
            )
        with col3:
            revisit = st.number_input(
                "Re-inspect successful sites (days)",
                min_value=1,
                max_value=365,
                value=inspection.revisit_after_days,
            )
            retry = st.number_input(
                "Retry failed sites (hours)",
                min_value=1,
                max_value=720,
                value=inspection.retry_after_hours,
            )
            user_agent = st.text_input("User agent", value=inspection.user_agent)

        submitted = st.form_submit_button("Save inspection settings", type="primary")

    if submitted:
        try:
            new_settings = AppSettings(
                discovery=settings.discovery,
                inspection=InspectionSettings(
                    enabled=enabled,
                    respect_robots_txt=respect_robots,
                    request_timeout_seconds=int(timeout),
                    max_pages_per_site=int(max_pages),
                    max_links_to_check=int(max_links),
                    max_sites_per_run=int(batch_size),
                    concurrency=int(concurrency),
                    min_seconds_between_requests=float(min_interval),
                    revisit_after_days=int(revisit),
                    retry_after_hours=int(retry),
                    user_agent=user_agent,
                ),
            )
        except Exception as exc:  # noqa: BLE001 - validation message to the user
            st.error(f"Invalid inspection settings: {exc}")
        else:
            save_settings(session, new_settings)
            st.success("Inspection settings saved.")
            st.rerun()

    ui.note(
        "Inspection reads public web pages only. It sends no forms, messages or emails, and "
        "the findings are rule-based heuristics: a missing signal is not proof that a business "
        "lacks the feature."
    )


def _flag_text(value: Optional[bool]) -> str:
    if value is None:
        return "—"
    return "Yes" if value else "No"


def _flag_tone(value: Optional[bool]) -> str:
    if value is None:
        return "neutral"
    return "green" if value else "amber"
