"""StudioAgent dashboard entry point.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import logging

import streamlit as st

from config.settings import SEARCH_MINUTE_CHOICES, load_settings, save_settings
from dashboard import cache as data_cache
from dashboard import components as ui
from dashboard import styles
from dashboard.filters import excluded_categories
from dashboard.pages import (
    automation,
    discovery,
    filters,
    leads,
    opportunities,
    overview,
    websites,
)
from database.connection import init_db, session_scope
from scheduler import get_scheduler, progress
from scheduler.service import STATE_PAUSED, STATE_RUNNING, STATE_STOPPED
from services.logging_service import setup_logging

logger = logging.getLogger(__name__)

PAGES = {
    "Overview": overview.render,
    "Autopilot": automation.render,
    "Discovery": discovery.render,
    "Websites": websites.render,
    "Opportunities": opportunities.render,
    "Leads": leads.render,
    "Filters": filters.render,
}


def _sidebar(session, settings) -> str:
    """Autopilot control plus live results, then the views that browse them."""
    scheduler = get_scheduler()
    status = scheduler.status()
    hidden = excluded_categories(settings)
    counts = data_cache.sidebar_counts(tuple(hidden), data_cache.current_db())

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

        _autopilot_button(scheduler, status, settings, session)
        _sidebar_loop_progress()

        st.caption("RESULTS")
        st.markdown(
            "".join(
                f'<div class="sa-kv"><span class="sa-kv-key">{label}</span>'
                f'<span class="sa-kv-value">{value}</span></div>'
                for label, value in [
                    ("Businesses", f"{counts['businesses']:,}"),
                    ("Websites checked", f"{counts['inspected']:,}"),
                    ("Opportunities", f"{counts['opportunities']:,}"),
                    ("Hot leads", f"{counts['hot']:,}"),
                ]
            ),
            unsafe_allow_html=True,
        )
        if hidden:
            st.caption(f"{len(hidden)} category filter(s) active — see Filters")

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


@st.fragment(run_every=3)
def _sidebar_loop_progress() -> None:
    """Live progress of the loop, refreshed in place while it runs."""
    state = progress.current()
    if state.status == progress.LOOP_IDLE:
        st.caption("Autopilot has not run a loop yet")
        return

    if state.is_running:
        st.progress(state.percent / 100, text=f"Loop running · {state.percent}%")
        step = state.current_step
        if step is not None:
            detail = f"{step.done:,} / {step.total:,}" if step.total else "starting"
            st.caption(f"{step.label} · {detail}")
        return

    failed = state.status == progress.LOOP_FAILED
    st.progress(state.percent / 100, text=f"Last loop · {state.percent}%")
    st.caption(
        ("Last loop failed" if failed else "Last loop finished")
        + (f" {state.finished_at.strftime('%H:%M')} UTC" if state.finished_at else "")
    )


def _autopilot_button(scheduler, status, settings, session) -> None:
    """Search window, then one click starts (or stops) the loop from any page."""
    choices = list(SEARCH_MINUTE_CHOICES)
    # Keep the sidebar control in step with settings saved elsewhere (the
    # Autopilot page writes the same value); a stale widget state would
    # otherwise be saved back over the newer setting.
    applied = st.session_state.get("_sa_search_minutes_applied")
    if applied != settings.discovery.search_minutes:
        st.session_state["sidebar_search_minutes"] = settings.discovery.search_minutes
        st.session_state["_sa_search_minutes_applied"] = settings.discovery.search_minutes
    minutes = st.selectbox(
        "Search time per loop",
        choices,
        index=choices.index(settings.discovery.search_minutes),
        format_func=lambda value: f"{value} minute" + ("s" if value != 1 else ""),
        key="sidebar_search_minutes",
        help=(
            "Each loop searches OpenStreetMap for this long, then inspects the new "
            "websites and scores the leads. Applies from the next loop."
        ),
    )
    if minutes != settings.discovery.search_minutes:
        try:
            updated = settings.model_copy(
                update={
                    "discovery": settings.discovery.model_copy(
                        update={"search_minutes": int(minutes)}
                    )
                }
            )
            save_settings(session, updated)
            data_cache.clear()
        except Exception as exc:  # noqa: BLE001 - surface a validation problem
            st.error(f"Search time could not be saved: {exc}")
        else:
            st.session_state["_sa_search_minutes_applied"] = int(minutes)
            st.caption("Search time saved — applies from the next loop.")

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
        st.markdown(
            ui.live_pill("Running")
            + " <span style='color:#7d8b9d;font-size:0.78rem'>results update as loops finish</span>",
            unsafe_allow_html=True,
        )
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
