"""Opportunities page: businesses with no website, or no mobile-ready one.

The list is built from stored facts, not from a score: a business without a
website, whose only profile is social, whose site does not answer, or whose
site has no mobile indicators. That means it is useful the moment discovery
stores a business, even before the autopilot has scored it.
"""

from __future__ import annotations

from typing import Optional

import pandas as pd
import streamlit as st
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from config.categories import category_label
from config.countries import country_name
from config.settings import load_settings
from dashboard import cache as data_cache
from dashboard import components as ui
from dashboard import details
from dashboard.filters import excluded_categories, hide_excluded
from dashboard.gaps import (
    GAP_ANY,
    GAP_LABELS,
    GAP_NOT_MOBILE,
    GAP_NO_WEBSITE,
    GAP_SOCIAL,
    GAP_UNREACHABLE,
    gap_condition,
    gap_label,
)
from database.models import LEAD_STATUS_LABELS, Business, WebsiteInspection
from inspection.service import latest_inspection_ranked_subquery
from opportunities.engine import latest_score_ranked_subquery

NEED_OPTIONS = [
    GAP_ANY,
    GAP_NO_WEBSITE,
    GAP_SOCIAL,
    GAP_NOT_MOBILE,
    GAP_UNREACHABLE,
]

SORTS = {
    "Highest score first": None,
    "Newest discovery": (Business.discovered_at.desc(), Business.id.desc()),
    "Business name (A–Z)": (Business.name.asc(),),
}


def render(session: Session) -> None:
    details.render_flash()
    settings = load_settings(session)
    hidden = excluded_categories(settings)
    counts = data_cache.web_gap_counts(tuple(hidden), data_cache.current_db())

    ui.page_header(
        "Opportunities",
        "The businesses that need a web presence most: no website at all, only a "
        "social profile, an unreachable site, or a site that is not mobile-friendly.",
    )

    if hidden:
        st.caption(
            f"{len(hidden)} categor(ies) are hidden by your filter and left out of "
            "these numbers and this list."
        )

    ui.metrics(
        [
            ("No website", ui.format_int(counts["no_website"]), "Needs a first site"),
            ("Social profile only", ui.format_int(counts["social_only"]), "No owned site"),
            ("Not mobile-friendly", ui.format_int(counts["not_mobile"]), "Phone visitors suffer"),
            ("Unreachable", ui.format_int(counts["unreachable"]), "Site does not answer"),
            ("Any gap", ui.format_int(counts["any"]), f"Of {ui.format_int(counts['total'])} stored"),
        ]
    )

    if counts["total"] == 0:
        ui.empty_state(
            "Nothing stored yet",
            "Open Autopilot and press Start autopilot. Opportunities appear as soon "
            "as the first loop stores businesses.",
        )
        return

    _render_table(session, settings, counts)


def _render_table(session: Session, settings, counts: dict[str, int]) -> None:
    facets = data_cache.database_facets(data_cache.current_db())

    with st.form("opportunity_filters"):
        col1, col2, col3 = st.columns([2.2, 1, 1])
        with col1:
            search = st.text_input(
                "Search",
                placeholder="Business name, city, address or phone",
                key="op_search",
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

        col4, col5 = st.columns([2, 1])
        with col4:
            need = st.selectbox(
                "Need",
                NEED_OPTIONS,
                format_func=lambda key: GAP_LABELS[key],
            )
        with col5:
            sort = st.selectbox("Sort by", list(SORTS))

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
        .where(gap_condition(need))
    )
    query = hide_excluded(query, settings)

    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                Business.name.ilike(term),
                Business.city.ilike(term),
                Business.address.ilike(term),
                Business.phone.ilike(term),
            )
        )
    if country != "All":
        query = query.where(Business.country == country)
    if category != "All":
        query = query.where(Business.category == category)

    ordering = SORTS[sort]
    if ordering is None:
        query = query.order_by(
            latest_score.c.score.desc().nulls_last(),
            Business.discovered_at.desc(),
            Business.id.asc(),
        )
    else:
        query = query.order_by(*ordering)

    rows = session.execute(query.limit(300)).all()
    if not rows:
        ui.empty_state(
            "Nothing in this view",
            "No stored business matches this need and these filters. Try "
            "\"Any web-presence gap\" or clear the search."
            if counts["any"]
            else "No web-presence gap is detected right now. Either the stored websites "
            "all look healthy, or none has been checked yet.",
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
                "Phone": business.phone or "",
                "Website": business.website or None,
                "Gap": gap_label(business, inspection),
                "Score": int(score_value) if score_value is not None else None,
                "Lead status": LEAD_STATUS_LABELS.get(business.status, business.status),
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
            height=min(560, 80 + 34 * len(frame)),
            on_select="rerun",
            selection_mode="single-row",
            key="opportunity_table",
            column_config={
                "Website": st.column_config.LinkColumn("Website", width="medium"),
                "Score": st.column_config.NumberColumn(width="small"),
                "Phone": st.column_config.TextColumn(width="small"),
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
        ui.note(
            "Click a website to open it, or select a row to see the inspection evidence "
            "and manage the lead."
        )
        return

    business = session.get(Business, selected_id)
    if business is not None:
        details.render_business_detail(session, business)
