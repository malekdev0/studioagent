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
from database.models import Business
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


def _sidebar(business_count: int) -> str:
    with st.sidebar:
        st.markdown(
            '<div class="sa-brand">'
            '<div class="sa-brand-mark">SA</div>'
            '<div><div class="sa-brand-name">StudioAgent</div>'
            '<div class="sa-brand-sub">Lead discovery</div></div>'
            "</div>",
            unsafe_allow_html=True,
        )
        st.markdown("<div style='height:1rem'></div>", unsafe_allow_html=True)
        page = st.radio("Navigation", list(PAGES), label_visibility="collapsed")
        st.markdown(
            f'<div class="sa-sidebar-foot">{business_count:,} businesses stored locally<br>'
            "OpenStreetMap · Overpass API<br>"
            "Research only — no messages are sent.</div>",
            unsafe_allow_html=True,
        )
    return page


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
            load_settings(session)  # validates stored settings
            business_count = int(session.scalar(select(func.count(Business.id))) or 0)
            page = _sidebar(business_count)
            PAGES[page](session)
    except Exception as exc:  # noqa: BLE001 - dashboard must show the failure
        st.error(f"Something went wrong while rendering this page: {exc}")
        logger.exception("Dashboard render failed")


if __name__ == "__main__":
    main()
