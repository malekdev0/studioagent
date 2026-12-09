"""StudioAgent dashboard entry point.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import logging

import streamlit as st

from dashboard import styles
from dashboard.pages import autopilot, database_page, opportunities, outreach_page
from database.connection import session_scope
from services import persistence
from services.logging_service import setup_logging

logger = logging.getLogger(__name__)

PAGES = {
    "Autopilot": autopilot.render,
    "Database": database_page.render,
    "Opportunities": opportunities.render,
    "Outreach": outreach_page.render,
}


def _sidebar() -> str:
    """Brand, the three workspace pages, and the attribution."""
    with st.sidebar:
        st.markdown(
            '<div class="sa-brand">'
            '<div class="sa-brand-mark">SA</div>'
            '<div><div class="sa-brand-name">StudioAgent</div>'
            '<div class="sa-brand-sub">Lead discovery</div></div>'
            "</div>",
            unsafe_allow_html=True,
        )
        st.markdown('<div class="sa-nav-label">Workspace</div>', unsafe_allow_html=True)
        page = st.radio("Navigation", list(PAGES), label_visibility="collapsed")
        st.markdown(
            '<div class="sa-sidebar-foot">'
            "Autopilot runs in the background.<br>"
            "OpenStreetMap · Overpass API<br>"
            "You approve every message it prepares.</div>",
            unsafe_allow_html=True,
        )
    return page


def _safety_banner() -> None:
    """Warn, before anything else, when the data is not saved off this server."""
    try:
        info = persistence.status()
    except Exception:  # noqa: BLE001 - a warning must never block the dashboard
        return
    if info["last_error"]:
        st.error(
            "Saving your data to GitHub failed, so it can disappear when this app "
            f"restarts. {info['last_error']} — open Database → Data safety & backup "
            "to try again or download a copy."
        )
    elif not info["remote_configured"]:
        st.warning(
            "Your businesses, contacts and settings live on this Streamlit server "
            "only. When the app restarts or redeploys, they are lost for good. To "
            "keep them: open Streamlit → Settings → Secrets and add "
            "`GITHUB_TOKEN` (a GitHub token with Contents: Read and write). The app "
            "then saves a copy to your repository after every change and restores "
            "it when it starts. Database → Data safety & backup has the details."
        )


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
        # Creates the schema and, once per process, restores or merges the saved
        # database copy so a redeploy never starts empty.
        persistence.prepare_database()
    except Exception as exc:  # noqa: BLE001 - fail loudly, not silently
        st.error(f"Database could not be initialised: {exc}")
        logger.exception("Database initialisation failed")
        return

    _safety_banner()

    try:
        page = _sidebar()
        with session_scope() as session:
            PAGES[page](session)
    except Exception as exc:  # noqa: BLE001 - dashboard must show the failure
        st.error(f"Something went wrong while rendering this page: {exc}")
        logger.exception("Dashboard render failed")


if __name__ == "__main__":
    main()
