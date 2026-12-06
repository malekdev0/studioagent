"""StudioAgent dashboard entry point.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import logging

import streamlit as st
from sqlalchemy import func, select

from config.settings import load_settings
from dashboard import styles
from dashboard.pages import (
    automation,
    discovery,
    leads,
    opportunities,
    overview,
    websites,
)
from database.connection import init_db, session_scope
from database.models import Business, WebsiteInspection
from opportunities.engine import analysis_stats
from scheduler import get_scheduler
from scheduler.service import STATE_PAUSED, STATE_RUNNING, STATE_STOPPED
from services.logging_service import setup_logging

logger = logging.getLogger(__name__)

PAGES = {
    "Overview": overview.render,
    "Discovery": discovery.render,
    "Automation": automation.render,
    "Websites": websites.render,
    "Opportunities": opportunities.render,
    "Leads": leads.render,
}


def _sidebar(session, settings) -> str:
    """Autopilot control plus live results, then the views that browse them."""
    scheduler = get_scheduler()
    status = scheduler.status()
    analysis = analysis_stats(session)
    inspected = int(
        session.scalar(
            select(func.count(func.distinct(WebsiteInspection.business_id)))
        )
        or 0
    )

    with st.sidebar:
        st.markdown(
            '<div class="sa-brand">'
            '<div class="sa-brand-mark">SA</div>'
            '<div><div class="sa-brand-name">StudioAgent</div>'
            '<div class="sa-brand-sub">Lead discovery</div></div>'
            "</div>",
            unsafe_allow_html=True,
        )
        st.markdown("<div style='height:0.6rem'></div>", unsafe_allow_html=True)

        _autopilot_button(scheduler, status, settings)

        st.caption("RESULTS")
        st.markdown(
            "".join(
                f'<div class="sa-kv"><span class="sa-kv-key">{label}</span>'
                f'<span class="sa-kv-value">{value}</span></div>'
                for label, value in [
                    ("Businesses", f"{analysis['total_businesses']:,}"),
                    ("Websites checked", f"{inspected:,}"),
                    ("Opportunities", f"{analysis['opportunities']:,}"),
                    ("Hot leads", f"{analysis['hot']:,}"),
                ]
            ),
            unsafe_allow_html=True,
        )

        st.markdown("<div style='height:0.9rem'></div>", unsafe_allow_html=True)
        st.caption("VIEWS")
        page = st.radio("Navigation", list(PAGES), label_visibility="collapsed")
        st.markdown(
            '<div class="sa-sidebar-foot">'
            "OpenStreetMap · Overpass API<br>"
            "Research only — no messages are sent.</div>",
            unsafe_allow_html=True,
        )
    return page


def _autopilot_button(scheduler, status, settings) -> None:
    """One click starts (or stops) the whole discovery loop from any page."""
    if status.state == STATE_STOPPED:
        if st.button(
            "Start autopilot",
            key="sidebar_autopilot_start",
            type="primary",
            use_container_width=True,
        ):
            try:
                scheduler.start(
                    settings.scheduler.intervals(),
                    run_immediately=settings.scheduler.run_immediately,
                )
            except Exception as exc:  # noqa: BLE001 - surface the failure
                st.error(f"Autopilot could not start: {exc}")
            else:
                st.rerun()
        st.caption("Discover → inspect → score, on repeat")
    elif status.state == STATE_RUNNING:
        if st.button(
            "Stop autopilot", key="sidebar_autopilot_stop", use_container_width=True
        ):
            scheduler.stop()
            st.rerun()
        st.caption("Running — results update as loops finish")
    else:
        if st.button(
            "Resume autopilot",
            key="sidebar_autopilot_resume",
            type="primary",
            use_container_width=True,
        ):
            scheduler.resume()
            st.rerun()
        if st.button(
            "Stop autopilot", key="sidebar_autopilot_stop_paused", use_container_width=True
        ):
            scheduler.stop()
            st.rerun()
        st.caption("Paused")


def main() -> None:
    st.set_page_config(
        page_title="StudioAgent",
        page_icon="◈",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    setup_logging()
    styles.inject()

    try:
        init_db()
    except Exception as exc:  # noqa: BLE001 - fail loudly, not silently
        st.error(f"Database could not be initialised: {exc}")
        logger.exception("Database initialisation failed")
        return

    try:
        with session_scope() as session:
            settings = load_settings(session)  # validates stored settings
            page = _sidebar(session, settings)
            PAGES[page](session)
    except Exception as exc:  # noqa: BLE001 - dashboard must show the failure
        st.error(f"Something went wrong while rendering this page: {exc}")
        logger.exception("Dashboard render failed")


if __name__ == "__main__":
    main()
