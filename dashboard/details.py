"""Business detail panel shared by the Database and Opportunities pages.

One panel, so a business reads the same wherever it is opened: the source
facts, the website inspection, the lead score, the detected needs, and the
private lead controls. Nothing here contacts anyone.
"""

from __future__ import annotations

import html
from typing import Optional

import streamlit as st
from sqlalchemy.orm import Session

from config.categories import category_label
from config.countries import country_name
from dashboard import components as ui
from database.models import LEAD_STATUS_LABELS, LEAD_STATUSES, Business
from inspection.service import latest_inspection_for
from inspection.website_checker import STATUS_LABELS as INSPECTION_STATUS_LABELS
from leads.management import (
    activity_for,
    activity_label,
    parse_tags,
    set_favorite,
    set_notes,
    set_status,
    set_tags,
    tags_of,
)
from opportunities.engine import latest_score_for, opportunities_for
from opportunities.rules import rule_label
from opportunities.scoring import PRIORITY_LABELS
from services import persistence

FLASH_KEY = "sa_business_flash"


def set_flash(message: str) -> None:
    """Queue a success message for the next render of the page."""
    st.session_state[FLASH_KEY] = message


def render_flash() -> None:
    message = st.session_state.pop(FLASH_KEY, None)
    if message:
        st.success(message)


def osm_url(business: Business) -> Optional[str]:
    """The OpenStreetMap page for this record, when the source is OSM."""
    kind, _sep, ref = (business.source_id or "").partition("/")
    if kind in {"node", "way", "relation"} and ref.isdigit():
        return f"https://www.openstreetmap.org/{kind}/{ref}"
    return None


def _contacted_channel(business: Business) -> str:
    from services.outreach import CHANNEL_LABELS

    return CHANNEL_LABELS.get(
        business.contacted_via or "", (business.contacted_via or "Contact").title()
    )


def _score_tone(priority: Optional[str]) -> str:
    if priority == "hot":
        return "red"
    if priority == "warm":
        return "amber"
    if priority == "cold":
        return "accent"
    return "neutral"


def render_business_detail(session: Session, business: Business) -> None:
    """Everything known about one business, plus the private lead controls."""
    ui.section(
        "Business details",
        "Source facts are stored exactly as delivered; missing values stay empty.",
    )

    left, right = st.columns([3, 2], gap="large")

    with left:
        st.markdown(f"### {html.escape(business.name)}")

        score = latest_score_for(session, business.id)
        pills = [ui.pill(category_label(business.category), "neutral")]
        if business.country:
            pills.append(ui.pill(country_name(business.country), "neutral"))
        if score is not None:
            pills.append(
                ui.pill(
                    f"{score.score}/100 · {PRIORITY_LABELS.get(score.priority, score.priority)}",
                    _score_tone(score.priority),
                )
            )
        st.markdown(" ".join(pills), unsafe_allow_html=True)

        links = []
        if business.website:
            links.append(f"[Open website]({business.website})")
        osm = osm_url(business)
        if osm:
            links.append(f"[View on OpenStreetMap]({osm})")
        if links:
            st.markdown(" · ".join(links))

        ui.key_values(
            [
                ("Industry", category_label(business.category)),
                ("Country", country_name(business.country)),
                ("City", business.city or "—"),
                ("Address", business.address or "—"),
                ("Phone", business.phone or "—"),
                ("Website", business.website or "Not listed by source"),
                ("Email", business.email or "None published"),
                ("Instagram", f"@{business.instagram}" if business.instagram else "None published"),
                ("Facebook", business.facebook or "None published"),
                (
                    "Contacted",
                    f"{_contacted_channel(business)} · {ui.format_datetime(business.contacted_at)}"
                    if business.contacted_at is not None
                    else "Not contacted yet",
                ),
                (
                    "Coordinates",
                    f"{business.latitude:.5f}, {business.longitude:.5f}"
                    if business.latitude is not None and business.longitude is not None
                    else "—",
                ),
            ]
        )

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

    _render_detected_needs(session, business)
    _render_edit_panel(session, business)
    _render_activity(session, business)


def _render_inspection_summary(session: Session, business: Business) -> None:
    st.markdown("**Website inspection**")
    inspection = latest_inspection_for(session, business.id)
    if inspection is None:
        ui.note("Not inspected yet. The autopilot checks it in an upcoming loop.")
        return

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
            for label, value in (
                ("HTTPS", inspection.https_enabled),
                ("Mobile", inspection.mobile_indicators),
                ("Contact page", inspection.contact_page_found),
                ("Booking", inspection.booking_found),
                ("Ordering", inspection.ordering_found),
                ("Online shop", inspection.ecommerce_found),
            )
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
    st.markdown("**Lead score**")
    score = latest_score_for(session, business.id)
    if score is None:
        ui.note("Not scored yet. The autopilot scores it at the end of its next loop.")
        return
    st.markdown(
        ui.pill(
            f"{score.score}/100 · {PRIORITY_LABELS.get(score.priority, score.priority)}",
            _score_tone(score.priority),
        ),
        unsafe_allow_html=True,
    )
    st.caption(f"Scored {ui.format_datetime(score.calculated_at)}")


def _render_detected_needs(session: Session, business: Business) -> None:
    detected = opportunities_for(session, business.id)
    if not detected:
        return
    ui.section("Detected needs", "Rule-based, from the stored data and website inspection")
    for opportunity in detected:
        st.markdown(
            f"**{html.escape(rule_label(opportunity.category))}** — "
            f"{html.escape(opportunity.description)}"
        )
        if opportunity.evidence:
            st.caption(opportunity.evidence)
        if opportunity.source_url:
            st.markdown(f"[Open the page checked]({opportunity.source_url})")


def _render_edit_panel(session: Session, business: Business) -> None:
    ui.section(
        "Manage lead",
        "Private to this database. Discovery never overwrites these values.",
    )

    with st.form(f"business_edit_{business.id}"):
        col1, col2, col3 = st.columns([1, 1, 2])
        with col1:
            current_status = business.status if business.status in LEAD_STATUSES else "new"
            status = st.selectbox(
                "Lead status",
                list(LEAD_STATUSES),
                index=list(LEAD_STATUSES).index(current_status),
                format_func=lambda value: LEAD_STATUS_LABELS.get(value, value),
                key=f"business_status_{business.id}",
            )
        with col2:
            favourite = st.checkbox(
                "Favourite",
                value=bool(business.is_favorite),
                key=f"business_fav_{business.id}",
            )
        with col3:
            tags_text = st.text_input(
                "Tags",
                value=", ".join(tags_of(business)),
                placeholder="vip, needs-menu, follow-up",
                help="Comma separated. Lower-case, duplicates removed, up to 20 tags.",
                key=f"business_tags_{business.id}",
            )

        notes = st.text_area(
            "Private notes",
            value=business.notes or "",
            height=120,
            placeholder="Context, call notes, next steps. Stored only in your local database.",
            key=f"business_notes_{business.id}",
        )

        submitted = st.form_submit_button("Save lead", type="primary")

    if not submitted:
        return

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
    persistence.autosave("lead update", force=True)

    set_flash(
        f"Saved {business.name}: {', '.join(changed)}."
        if changed
        else f"No changes to save for {business.name}."
    )
    st.rerun()


def _render_activity(session: Session, business: Business) -> None:
    entries = activity_for(session, business.id)
    if not entries:
        return
    with st.expander(f"Activity history ({len(entries)})", expanded=False):
        for entry in entries:
            st.markdown(
                f"{ui.pill(activity_label(entry.activity_type), 'neutral')} "
                f"{html.escape(entry.description or '')} "
                f"<span style='opacity:.6'>· {ui.format_datetime(entry.created_at)}</span>",
                unsafe_allow_html=True,
            )
