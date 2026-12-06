"""Leads page: searchable, filterable business table with an editable detail panel."""

from __future__ import annotations

import html
from typing import Optional

import pandas as pd
import streamlit as st
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from config.categories import category_label
from config.countries import country_name
from config.settings import load_settings
from dashboard import components as ui
from dashboard.filters import excluded_categories, hide_excluded
from database.models import LEAD_STATUS_LABELS, LEAD_STATUSES, Business
from inspection.service import latest_inspection_for
from inspection.website_checker import STATUS_LABELS as INSPECTION_STATUS_LABELS
from leads.management import (
    activity_for,
    activity_label,
    known_tags,
    lead_stats,
    parse_tags,
    set_favorite,
    set_notes,
    set_status,
    set_tags,
    tag_condition,
    tags_of,
)
from opportunities.engine import latest_score_for, opportunities_for
from opportunities.rules import rule_label
from opportunities.scoring import PRIORITY_LABELS

SORT_OPTIONS = {
    "Newest discovery": (Business.discovered_at.desc(), Business.id.desc()),
    "Oldest discovery": (Business.discovered_at.asc(), Business.id.asc()),
    "Recently updated": (Business.last_updated_at.desc(), Business.id.desc()),
    "Business name (A–Z)": (Business.name.asc(),),
    "Country": (Business.country.asc(), Business.city.asc(), Business.name.asc()),
}

FLASH_KEY = "lead_flash"


def render(session: Session) -> None:
    flash = st.session_state.pop(FLASH_KEY, None)

    ui.page_header(
        "Leads",
        "Every discovered business, searchable locally. Discovery never contacts anyone.",
    )
    if flash:
        st.success(flash)

    settings = load_settings(session)
    hidden = excluded_categories(settings)
    total_query = select(func.count(Business.id))
    if hidden:
        total_query = total_query.where(Business.category.notin_(hidden))
    total = int(session.scalar(total_query) or 0)
    if hidden:
        st.caption(
            f"{len(hidden)} filtered categor(ies) are hidden here; manage them on the "
            "Filters page."
        )
    if total == 0:
        ui.empty_state(
            "No leads yet",
            "Start the autopilot; discovery collects real businesses as its first step.",
        )
        return

    with st.form("lead_filters"):
        col1, col2, col3 = st.columns([2, 1, 1])
        with col1:
            search = st.text_input(
                "Search", placeholder="Business name, city, address or tag", key="lead_search"
            )
        with col2:
            country_options = ["All"] + sorted(
                {
                    code
                    for (code,) in session.execute(
                        select(Business.country).where(Business.country.is_not(None)).distinct()
                    ).all()
                }
            )
            country = st.selectbox(
                "Country", country_options, format_func=lambda c: "All countries" if c == "All" else country_name(c)
            )
        with col3:
            category_options = ["All"] + sorted(
                {
                    code
                    for (code,) in session.execute(
                        select(Business.category).where(Business.category.is_not(None)).distinct()
                    ).all()
                }
            )
            category = st.selectbox(
                "Industry",
                category_options,
                format_func=lambda c: "All industries" if c == "All" else category_label(c),
            )

        col4, col5, col6, col7, col8 = st.columns([1, 1, 1, 1, 1])
        with col4:
            website = st.selectbox("Website", ["All", "Listed", "Not listed"])
        with col5:
            lead_status = st.selectbox(
                "Lead status",
                ["All"] + list(LEAD_STATUSES),
                format_func=lambda s: "All statuses" if s == "All" else LEAD_STATUS_LABELS.get(s, s),
            )
        with col6:
            tag_options = ["All"] + known_tags(session)
            tag = st.selectbox(
                "Tag", tag_options, format_func=lambda t: "All tags" if t == "All" else t
            )
        with col7:
            sort = st.selectbox("Sort by", list(SORT_OPTIONS))
        with col8:
            favourites_only = st.checkbox("Favourites only")

        st.form_submit_button("Apply filters")

    query = select(Business)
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
        query = query.where(or_(Business.website.is_(None), Business.website == ""))
    if lead_status != "All":
        query = query.where(Business.status == lead_status)
    if tag != "All":
        query = query.where(tag_condition(tag))
    if favourites_only:
        query = query.where(Business.is_favorite.is_(True))

    query = query.order_by(*SORT_OPTIONS[sort]).limit(400)
    businesses = session.scalars(query).all()
    if len(businesses) == 400:
        st.caption("Showing the first 400 leads; narrow the filters to see the rest.")

    stats = lead_stats(session)
    ui.section(
        f"{len(businesses):,} of {total:,} leads",
        f"{stats.favourites:,} favourites · {stats.active:,} in progress · "
        f"{stats.tagged:,} tagged · {stats.with_notes:,} with notes",
    )

    frame = pd.DataFrame(
        [
            {
                "id": business.id,
                "Business": business.name,
                "Industry": category_label(business.category),
                "Country": country_name(business.country),
                "City": business.city or "—",
                "Website": business.website or "Not listed",
                "Status": LEAD_STATUS_LABELS.get(business.status, business.status),
                "Tags": business.tags or "",
                "Favourite": "★" if business.is_favorite else "",
                "Discovered (UTC)": business.discovered_at.strftime("%Y-%m-%d"),
            }
            for business in businesses
        ]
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
            key="leads_table",
            column_config={
                "Website": st.column_config.TextColumn(width="medium"),
                "Tags": st.column_config.TextColumn(width="medium"),
                "Favourite": st.column_config.TextColumn(width="small"),
                "Discovered (UTC)": st.column_config.TextColumn(width="small"),
            },
        )
        rows = event.selection.rows if event and event.selection else []
        if rows:
            selected_id = int(frame.iloc[rows[0]]["id"])
    except Exception:  # noqa: BLE001 - older Streamlit versions lack selection events
        st.dataframe(frame.drop(columns=["id"]), use_container_width=True, hide_index=True)

    if selected_id is None:
        ui.note("Select a row to open the business details and manage the lead.")
        return

    business = session.get(Business, selected_id)
    if business is not None:
        _render_detail(session, business)


def _render_detail(session: Session, business: Business) -> None:
    ui.section(
        "Business details",
        "Source facts are stored exactly as delivered; missing values are null, never invented.",
    )

    left, right = st.columns([3, 2], gap="large")

    with left:
        st.markdown(f"### {html.escape(business.name)}")
        ui.key_values(
            [
                ("Industry", category_label(business.category)),
                ("Country", country_name(business.country)),
                ("City", business.city or "—"),
                ("Address", business.address or "—"),
                ("Phone", business.phone or "—"),
                ("Website", business.website or "Not listed by source"),
                (
                    "Coordinates",
                    f"{business.latitude:.5f}, {business.longitude:.5f}"
                    if business.latitude is not None and business.longitude is not None
                    else "—",
                ),
            ]
        )
        if business.website:
            st.markdown(f"[Open website]({business.website})")

    with right:
        ui.key_values(
            [
                ("Source", business.source),
                ("Source record", business.source_id),
                ("Discovered", ui.format_datetime(business.discovered_at)),
                ("Last updated", ui.format_datetime(business.last_updated_at)),
            ]
        )
        _render_inspection_summary(session, business)
        _render_score_summary(session, business)

    _render_edit_panel(session, business)
    _render_activity(session, business)


def _render_edit_panel(session: Session, business: Business) -> None:
    ui.section(
        "Manage lead",
        "Private to this database. Discovery never overwrites notes, tags, status or favourites.",
    )

    with st.form(f"lead_edit_form_{business.id}"):
        col1, col2, col3 = st.columns([1, 1, 2])
        with col1:
            current_status = business.status if business.status in LEAD_STATUSES else "new"
            status = st.selectbox(
                "Lead status",
                list(LEAD_STATUSES),
                index=list(LEAD_STATUSES).index(current_status),
                format_func=lambda s: LEAD_STATUS_LABELS.get(s, s),
                key=f"lead_status_{business.id}",
            )
        with col2:
            favourite = st.checkbox(
                "Favourite", value=bool(business.is_favorite), key=f"lead_fav_{business.id}"
            )
        with col3:
            tags_text = st.text_input(
                "Tags",
                value=", ".join(tags_of(business)),
                placeholder="vip, needs-menu, follow-up",
                help="Comma separated. Lower-case, duplicates removed, up to "
                "20 tags of 40 characters.",
                key=f"lead_tags_{business.id}",
            )

        notes = st.text_area(
            "Private notes",
            value=business.notes or "",
            height=140,
            placeholder="Context, call notes, next steps. Stored only in your local database.",
            key=f"lead_notes_{business.id}",
        )

        submitted = st.form_submit_button("Save lead", type="primary")

    if not submitted:
        return

    # Validate before touching anything so a rejected form changes nothing.
    try:
        parsed_tags = parse_tags(tags_text)
    except ValueError as exc:
        st.error(str(exc))
        return

    changed: list[str] = []
    if set_status(session, business, status):
        changed.append("status")
    if set_favorite(session, business, favourite):
        changed.append("favourite")
    if set_tags(session, business, parsed_tags):
        changed.append("tags")
    if set_notes(session, business, notes):
        changed.append("notes")

    session.commit()

    if changed:
        st.session_state[FLASH_KEY] = (
            f"Saved {business.name}: {', '.join(changed)}."
        )
    else:
        st.session_state[FLASH_KEY] = f"No changes to save for {business.name}."
    st.rerun()


def _render_activity(session: Session, business: Business) -> None:
    entries = activity_for(session, business.id)
    if not entries:
        ui.note(
            "No manual changes yet. Status, tag, favourite and note edits are recorded here."
        )
        return

    with st.expander(f"Activity history ({len(entries)})", expanded=False):
        for entry in entries:
            st.markdown(
                f"{ui.pill(activity_label(entry.activity_type), 'neutral')} "
                f"{html.escape(entry.description or '')} "
                f"<span style='opacity:.6'>· {ui.format_datetime(entry.created_at)}</span>",
                unsafe_allow_html=True,
            )


def _render_inspection_summary(session: Session, business: Business) -> None:
    """Latest website inspection for this lead, if one has been stored."""
    st.markdown("**Website inspection**")
    inspection = latest_inspection_for(session, business.id)
    if inspection is None:
        ui.note(
            "Not inspected yet. The autopilot inspects it in an upcoming loop."
        )
        return

    flags = [
        ("HTTPS", inspection.https_enabled),
        ("Mobile", inspection.mobile_indicators),
        ("Contact page", inspection.contact_page_found),
        ("Booking", inspection.booking_found),
        ("Ordering", inspection.ordering_found),
        ("Online shop", inspection.ecommerce_found),
    ]

    def flag_text(value: Optional[bool]) -> str:
        return "—" if value is None else ("Yes" if value else "No")

    st.markdown(
        ui.pill(
            INSPECTION_STATUS_LABELS.get(inspection.status, inspection.status),
            "green" if inspection.status == "ok" else "amber",
        )
        + " "
        + " ".join(
            ui.pill(f"{label}: {flag_text(value)}", "green" if value else "neutral")
            for label, value in flags
        )
        + (
            " " + ui.pill(f"Broken links: {inspection.broken_links}", "red")
            if inspection.broken_links
            else ""
        ),
        unsafe_allow_html=True,
    )
    st.caption(f"Inspected {ui.format_datetime(inspection.inspected_at)}")


def _render_score_summary(session: Session, business: Business) -> None:
    """Latest lead score and detected needs for this lead."""
    st.markdown("**Lead score**")
    score = latest_score_for(session, business.id)
    if score is None:
        ui.note(
            "Not scored yet. The autopilot scores it at the end of its next loop."
        )
        return

    tone = "red" if score.priority == "hot" else "amber" if score.priority == "warm" else "neutral"
    st.markdown(
        ui.pill(f"{score.score}/100 · {PRIORITY_LABELS.get(score.priority, score.priority)}", tone),
        unsafe_allow_html=True,
    )
    st.caption(f"Scored {ui.format_datetime(score.calculated_at)}")

    detected = opportunities_for(session, business.id)
    if detected:
        st.markdown("**Detected opportunities**")
        for opportunity in detected[:6]:
            st.markdown(f"- {html.escape(rule_label(opportunity.category))}")
