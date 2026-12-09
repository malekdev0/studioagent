"""Database page: every discovered business, good or not, with the filters.

The table is the source of truth: it shows what discovery stored, what the
website check found, and the score — including the businesses that turned out
to be a poor fit. Clicking a website opens it; selecting a row opens the full
detail and the private lead controls.
"""

from __future__ import annotations

from typing import Optional

import pandas as pd
import streamlit as st
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from config.categories import ALL_CATEGORY_KEYS, CATEGORIES, category_label
from config.countries import country_name
from config.settings import DiscoverySettings, load_settings, save_settings
from dashboard import cache as data_cache
from dashboard import components as ui
from dashboard import details
from dashboard.filters import excluded_categories, hide_excluded
from database.models import LEAD_STATUS_LABELS, LEAD_STATUSES, Business, WebsiteInspection
from inspection.service import latest_inspection_ranked_subquery
from inspection.website_checker import (
    INSPECTION_BLOCKED,
    INSPECTION_ERROR,
    STATUS_LABELS as SITE_STATUS_LABELS,
)
from opportunities.engine import latest_score_ranked_subquery
from services import outreach, persistence

SORT_OPTIONS = {
    "Newest discovery": (Business.discovered_at.desc(), Business.id.desc()),
    "Oldest discovery": (Business.discovered_at.asc(), Business.id.asc()),
    "Business name (A–Z)": (Business.name.asc(),),
    "Country": (Business.country.asc(), Business.city.asc(), Business.name.asc()),
    "Highest score": None,
}

SITE_FILTERS = ["All", "Checked", "Not checked", "Unreachable", "Blocked"]

CONTACTED_FILTERS = [
    "All",
    "Not contacted",
    "Contacted",
    "Contacted by email",
    "Contacted by Instagram",
    "Contacted by Facebook",
]


def render(session: Session) -> None:
    details.render_flash()
    settings = load_settings(session)
    hidden = excluded_categories(settings)
    counts = data_cache.database_counts(tuple(hidden), data_cache.current_db())

    ui.page_header(
        "Database",
        "Everything discovery has stored — the strong leads and the weak ones. "
        "Search it, filter it, and open any business to see the evidence.",
    )

    if hidden:
        st.caption(
            f"{len(hidden)} categor(ies) are hidden by your filter and left out of "
            "these numbers and the table. Remove the filter below to see them again."
        )

    ui.metrics(
        [
            ("Businesses", ui.format_int(counts["total"]), "All stored records"),
            ("With a website", ui.format_int(counts["with_website"]), "Listed by the source"),
            ("No website", ui.format_int(counts["no_website"]), "A first web presence is missing"),
            ("Sites checked", ui.format_int(counts["inspected"]), "Has an inspection"),
            ("Opportunities", ui.format_int(counts["opportunities"]), "Detected needs"),
            ("Hot leads", ui.format_int(counts["hot"]), "Highest scores"),
        ]
    )

    if counts["total"] == 0:
        ui.empty_state(
            "Nothing stored yet",
            "Open Autopilot and press Start autopilot. Businesses appear here as the "
            "first loop stores them.",
        )
        _render_category_filter(session, settings)
        _render_data_safety()
        return

    _render_table(session, settings)
    _render_category_filter(session, settings)
    _render_data_safety()


def _render_table(session: Session, settings) -> None:
    facets = data_cache.database_facets(data_cache.current_db())

    with st.form("database_filters"):
        col1, col2, col3, col4 = st.columns([2.2, 1, 1, 1])
        with col1:
            search = st.text_input(
                "Search",
                placeholder="Business name, city, address or tag",
                key="db_search",
            )
        with col2:
            country = st.selectbox(
                "Country",
                ["All"] + facets["countries"],
                format_func=lambda code: "All countries"
                if code == "All"
                else country_name(code),
            )
        with col3:
            category = st.selectbox(
                "Industry",
                ["All"] + facets["categories"],
                format_func=lambda code: "All industries"
                if code == "All"
                else category_label(code),
            )
        with col4:
            website = st.selectbox("Website", ["All", "Listed", "Not listed"])

        col5, col6, col7, col8, col9 = st.columns([1, 1, 1, 1, 1])
        with col5:
            site_filter = st.selectbox("Website check", SITE_FILTERS)
        with col6:
            lead_status = st.selectbox(
                "Lead status",
                ["All"] + list(LEAD_STATUSES),
                format_func=lambda value: "All statuses"
                if value == "All"
                else LEAD_STATUS_LABELS.get(value, value),
            )
        with col7:
            contacted_filter = st.selectbox("Contacted", CONTACTED_FILTERS)
        with col8:
            sort = st.selectbox("Sort by", list(SORT_OPTIONS))
        with col9:
            favourites_only = st.checkbox("Favourites only")

        st.form_submit_button("Apply filters")

    latest_inspection = latest_inspection_ranked_subquery()
    latest_score = latest_score_ranked_subquery()

    query = (
        select(
            Business,
            WebsiteInspection,
            latest_score.c.score,
            latest_score.c.priority,
        )
        .outerjoin(latest_inspection, latest_inspection.c.business_id == Business.id)
        .outerjoin(
            WebsiteInspection, WebsiteInspection.id == latest_inspection.c.inspection_id
        )
        .outerjoin(latest_score, latest_score.c.business_id == Business.id)
    )
    query = hide_excluded(query, settings)

    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                Business.name.ilike(term),
                Business.city.ilike(term),
                Business.address.ilike(term),
                Business.tags.ilike(term),
            )
        )
    if country != "All":
        query = query.where(Business.country == country)
    if category != "All":
        query = query.where(Business.category == category)
    if website == "Listed":
        query = query.where(Business.website.is_not(None), Business.website != "")
    elif website == "Not listed":
        query = query.where(
            or_(Business.website.is_(None), Business.website == "")
        )
    if site_filter == "Checked":
        query = query.where(WebsiteInspection.id.is_not(None))
    elif site_filter == "Not checked":
        query = query.where(WebsiteInspection.id.is_(None))
    elif site_filter == "Unreachable":
        query = query.where(WebsiteInspection.status == INSPECTION_ERROR)
    elif site_filter == "Blocked":
        query = query.where(WebsiteInspection.status == INSPECTION_BLOCKED)
    if lead_status != "All":
        query = query.where(Business.status == lead_status)
    if contacted_filter == "Not contacted":
        query = query.where(Business.contacted_at.is_(None))
    elif contacted_filter == "Contacted":
        query = query.where(Business.contacted_at.is_not(None))
    elif contacted_filter == "Contacted by email":
        query = query.where(Business.contacted_via == outreach.OUTREACH_EMAIL)
    elif contacted_filter == "Contacted by Instagram":
        query = query.where(Business.contacted_via == outreach.OUTREACH_INSTAGRAM)
    elif contacted_filter == "Contacted by Facebook":
        query = query.where(Business.contacted_via == outreach.OUTREACH_FACEBOOK)
    if favourites_only:
        query = query.where(Business.is_favorite.is_(True))

    ordering = SORT_OPTIONS[sort]
    if ordering is None:
        query = query.order_by(
            latest_score.c.score.desc().nulls_last(), Business.id.asc()
        )
    else:
        query = query.order_by(*ordering)

    rows = session.execute(query.limit(300)).all()
    if not rows:
        ui.empty_state(
            "Nothing in this view",
            "No stored business matches these filters. Clear one of them to see more.",
        )
        return
    if len(rows) == 300:
        st.caption("Showing the first 300 businesses; narrow the filters to see the rest.")

    frame = pd.DataFrame(
        [
            {
                "id": business.id,
                "Business": business.name,
                "Industry": category_label(business.category),
                "Country": country_name(business.country),
                "City": business.city or "",
                "Website": business.website or None,
                "Website check": SITE_STATUS_LABELS.get(
                    inspection.status, inspection.status
                )
                if inspection is not None
                else "Not checked",
                "Score": int(score_value) if score_value is not None else None,
                "Lead status": LEAD_STATUS_LABELS.get(business.status, business.status),
                "Contacted": _contacted_label(business),
                "Discovered": business.discovered_at.strftime("%Y-%m-%d"),
            }
            for business, inspection, score_value, _priority in rows
        ]
    )

    selected_id: Optional[int] = None
    try:
        event = st.dataframe(
            frame.drop(columns=["id"]),
            use_container_width=True,
            hide_index=True,
            height=min(620, 80 + 34 * len(frame)),
            on_select="rerun",
            selection_mode="single-row",
            key="database_table",
            column_config={
                "Website": st.column_config.LinkColumn(
                    "Website", width="medium"
                ),
                "Score": st.column_config.NumberColumn(width="small"),
                "Contacted": st.column_config.TextColumn(width="medium"),
                "Discovered": st.column_config.TextColumn(width="small"),
            },
        )
        selected_rows = event.selection.rows if event and event.selection else []
        if selected_rows:
            selected_id = int(frame.iloc[selected_rows[0]]["id"])
    except Exception:  # noqa: BLE001 - older Streamlit versions lack selection events
        st.dataframe(
            frame.drop(columns=["id"]),
            use_container_width=True,
            hide_index=True,
        )

    if selected_id is None:
        ui.note("Click a website to open it, or select a row to open the business details.")
        return

    business = session.get(Business, selected_id)
    if business is not None:
        details.render_business_detail(session, business)


def _contacted_label(business: Business) -> str:
    """One honest cell: never contacted, or the channel and date."""
    if business.contacted_at is None:
        return "—"
    channel = outreach.CHANNEL_LABELS.get(
        business.contacted_via or "", (business.contacted_via or "Contact").title()
    )
    return f"{channel} · {business.contacted_at.strftime('%Y-%m-%d')}"


def _render_category_filter(session: Session, settings) -> None:
    hidden = excluded_categories(settings)
    with st.expander(
        f"Hide business categories ({len(hidden)} hidden)" if hidden else "Hide business categories",
        expanded=False,
    ):
        st.caption(
            "Hidden categories are never searched for again, and their businesses are left "
            "out of every list and count. Nothing is deleted, so removing the filter brings "
            "everything back."
        )
        with st.form("database_category_filter"):
            chosen = st.multiselect(
                "Categories to hide",
                options=list(ALL_CATEGORY_KEYS),
                default=hidden,
                format_func=lambda key: CATEGORIES[key].label,
            )
            submitted = st.form_submit_button(
                "Save category filter", type="primary"
            )

        if not submitted:
            return

        try:
            discovery = DiscoverySettings(
                **{
                    **settings.discovery.model_dump(),
                    "excluded_categories": list(chosen),
                }
            )
            new_settings = settings.model_copy(update={"discovery": discovery})
        except Exception as exc:  # noqa: BLE001 - validation message to the user
            st.error(f"That filter cannot be saved: {exc}")
            return

        save_settings(session, new_settings)
        data_cache.clear()
        persistence.autosave("category filter", force=True)
        details.set_flash(
            f"Category filter saved: {len(chosen)} hidden. "
            "The running autopilot applies it to its next step."
        )
        st.rerun()


def _render_data_safety() -> None:
    """Backup, download and restore: the database survives a redeploy."""
    info = persistence.status()
    with st.expander("Data safety & backup", expanded=False):
        st.caption(
            "A snapshot is written after every autopilot step and every change you "
            "make here. On Streamlit Community Cloud the repository copy is what "
            "brings the data back after a restart."
        )
        ui.key_values(
            [
                ("Stored businesses", ui.format_int(info["businesses"])),
                ("Local snapshot", ui.format_datetime(info["local_saved_at"])),
                (
                    "Repository copy",
                    f"{info['repo']} · {info['remote_path']}",
                ),
                (
                    "Last upload",
                    ui.format_datetime(info["last_sync"])
                    if info["remote_configured"]
                    else "Automatic saving is off",
                ),
            ]
        )
        if info["last_action"]:
            st.caption(info["last_action"])
        if info["last_error"]:
            st.error(info["last_error"])

        if not info["remote_configured"]:
            st.warning(
                "Automatic off-site saving is OFF: a Streamlit restart starts with "
                "an empty database. To turn it on:\n\n"
                "1. On GitHub open **Settings → Developer settings → Personal access "
                "tokens → Fine-grained tokens → Generate new token**.\n"
                f"2. Give it access to **{info['repo']}** only, and set "
                "**Contents: Read and write**.\n"
                "3. In Streamlit Cloud open your app → **Settings → Secrets** and add "
                '`GITHUB_TOKEN = "<your token>"`.\n'
                "4. Reopen the app. From then on it saves a copy to the repository "
                "after every change and restores it at start."
            )

        left, right = st.columns(2, gap="large")
        with left:
            if st.button(
                "Save a copy now", key="db_save_now", use_container_width=True
            ):
                if persistence.autosave("manual save", force=True):
                    details.set_flash("Database snapshot saved.")
                    st.rerun()
                st.error(
                    persistence.status()["last_error"]
                    or "The snapshot could not be saved."
                )

        with right:
            try:
                payload = persistence.snapshot_bytes()
            except Exception:  # noqa: BLE001 - an empty database has nothing to save
                payload = None
            if payload:
                st.download_button(
                    "Download backup",
                    data=payload,
                    file_name="studioagent-backup.db.gz",
                    mime="application/gzip",
                    key="db_download",
                    use_container_width=True,
                )

        st.markdown("**Restore or merge a backup**")
        st.caption(
            "Merging is safe to repeat: businesses you already have are updated, never "
            "duplicated, and your notes, tags and statuses are kept."
        )
        uploaded = st.file_uploader(
            "Choose a StudioAgent backup",
            type=["gz", "db", "sqlite"],
            key="db_restore_file",
        )
        if uploaded is not None and st.button(
            "Merge this backup", key="db_merge", type="primary"
        ):
            try:
                counts = persistence.merge_bytes(uploaded.getvalue())
            except Exception as exc:  # noqa: BLE001 - explain the bad file
                st.error(f"That backup could not be merged: {exc}")
            else:
                data_cache.clear()
                persistence.autosave("restored backup", force=True)
                details.set_flash(persistence.merge_summary(counts))
                st.rerun()
