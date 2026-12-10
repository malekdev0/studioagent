"""Leftovers: businesses that can only be reached on Instagram or Facebook.

Discovery finds businesses that published no email address but did publish an
Instagram handle or a Facebook page. The app cannot send those messages, so
this page lines them up: open the chat, copy the saved message, press send.
A business leaves the list once it is marked as contacted, or as not
interested.
"""

from __future__ import annotations

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

import streamlit as st

from config.settings import AppSettings, load_settings
from dashboard import cache as data_cache
from dashboard import components as ui
from dashboard.filters import hide_excluded
from database.connection import session_scope
from database.models import (
    OUTREACH_COPIED,
    OUTREACH_FACEBOOK,
    OUTREACH_INSTAGRAM,
    Business,
)
from services import outreach, persistence

FLASH_KEY = "leftovers_flash"
OPENED_KEY = "leftovers_opened"
CHANNEL_FILTER_KEY = "leftovers_channel"
SEARCH_KEY = "leftovers_search"

LIST_LIMIT = 50

SKIPPED_STATUSES = ("not_interested", "archived")


def render(session: Session) -> None:
    settings = load_settings(session)
    flash = st.session_state.pop(FLASH_KEY, None)

    ui.page_header(
        "Leftovers",
        "Businesses with no email address that can still be reached on Instagram "
        "or Facebook. Open the chat, copy the message, press send.",
    )
    if flash:
        st.success(flash)

    rows = _load(session, settings)
    _render_filters(rows)
    _render_list(rows, settings)


# ---------------------------------------------------------------------- queries
def _load(session: Session, settings: AppSettings) -> list[Business]:
    """Social-only businesses that are still waiting for a message."""
    query = select(Business).where(
        or_(Business.email.is_(None), Business.email == ""),
        or_(
            and_(Business.instagram.is_not(None), Business.instagram != ""),
            and_(Business.facebook.is_not(None), Business.facebook != ""),
        ),
        or_(Business.status.is_(None), Business.status.notin_(SKIPPED_STATUSES)),
    )
    query = hide_excluded(query, settings)
    rows = session.scalars(
        query.order_by(Business.id.desc()).limit(2000)
    ).all()
    # A contacted business leaves the list unless the user allows re-contact.
    return [row for row in rows if outreach.can_contact(row, settings.outreach)]


def _channel_of(business: Business) -> str:
    return OUTREACH_INSTAGRAM if business.instagram else OUTREACH_FACEBOOK


def _render_filters(rows: list[Business]) -> None:
    instagram = sum(1 for business in rows if business.instagram)
    facebook = sum(1 for business in rows if business.facebook)
    both = sum(
        1 for business in rows if business.instagram and business.facebook
    )
    ui.metrics(
        [
            ("Left over", f"{len(rows):,}", "No email address"),
            ("Instagram", f"{instagram:,}", "Handle published"),
            ("Facebook", f"{facebook:,}", "Page published"),
            ("Both", f"{both:,}", "Two ways to reach them"),
        ]
    )

    st.radio(
        "Show",
        ["All", "Instagram", "Facebook"],
        horizontal=True,
        key=CHANNEL_FILTER_KEY,
        help="Show only one channel, or both.",
    )
    st.text_input(
        "Search",
        key=SEARCH_KEY,
        placeholder="Business name",
        label_visibility="collapsed",
    )


def _visible(rows: list[Business]) -> list[Business]:
    choice = st.session_state.get(CHANNEL_FILTER_KEY, "All")
    needle = str(st.session_state.get(SEARCH_KEY, "") or "").strip().lower()
    opened: set[int] = st.session_state.setdefault(OPENED_KEY, set())

    result: list[Business] = []
    for business in rows:
        if choice == "Instagram" and not business.instagram:
            continue
        if choice == "Facebook" and not business.facebook:
            continue
        if needle and needle not in (business.name or "").lower():
            continue
        if business.contacted_at is not None and business.id not in opened:
            continue
        result.append(business)
    result.sort(key=lambda item: item.contacted_at is not None)
    return result


# ------------------------------------------------------------------------- list
def _render_list(rows: list[Business], settings: AppSettings) -> None:
    visible = _visible(rows)
    if not visible:
        ui.empty_state(
            "Nothing left over",
            "Every business found so far either has an email address or was "
            "already handled. The autopilot adds new ones as it finds them.",
        )
        return

    st.caption(
        f"{len(visible)} business(es) to open by hand. Each one leaves the list "
        "once you open its chat."
    )
    o = settings.outreach
    for business in visible[:LIST_LIMIT]:
        _render_card(business, o)

    if len(visible) > LIST_LIMIT:
        st.caption(
            f"Showing the first {LIST_LIMIT} of {len(visible)}. Handle these, then "
            "the list continues."
        )


def _render_card(business: Business, o) -> None:
    opened: set[int] = st.session_state.setdefault(OPENED_KEY, set())
    channel = _channel_of(business)
    route = outreach.route_for(business, [channel])
    subject, body = outreach.message_for(business, channel, o)

    with st.container(border=True):
        head = st.columns([3, 1.2])
        head[0].markdown(
            f"**{business.name}** — {outreach.CHANNEL_LABELS[channel]} · "
            f"`{route.contact if route else ''}`"
        )
        if route is not None and route.link:
            head[1].link_button(
                f"Open {outreach.CHANNEL_LABELS[channel]}",
                route.link,
                use_container_width=True,
                on_click=_mark_opened,
                args=(business.id, channel, subject, body),
            )
        if business.city or business.country:
            where = ", ".join(part for part in (business.city, business.country) if part)
            st.caption(where)
        if business.id in opened:
            st.caption(
                "Opened — marked as contacted. Copy the message below if you still "
                "need it."
            )
        st.code(body, language=None)
        actions = st.columns([1, 1, 3])
        if actions[0].button(
            "Not interested",
            key=f"leftovers_skip_{business.id}",
            use_container_width=True,
        ):
            _set_status(business.id, "not_interested", "not interested")
        if business.id not in opened and actions[1].button(
            "Mark as contacted",
            key=f"leftovers_mark_{business.id}",
            use_container_width=True,
        ):
            _mark_opened(business.id, channel, subject, body)
            st.rerun()


# ----------------------------------------------------------------------- writes
def _mark_opened(business_id: int, channel: str, subject: str, body: str) -> None:
    """Log the opened chat and flag the business as contacted."""
    with session_scope() as session:
        business = session.get(Business, business_id)
        if business is None:
            return
        route = outreach.ContactRoute(
            channel=channel,
            contact=outreach.channel_contact(business, channel) or "",
        )
        outreach.log_message(
            session,
            business,
            route,
            subject=subject,
            body=body,
            status=OUTREACH_COPIED,
        )
        name = business.name

    st.session_state.setdefault(OPENED_KEY, set()).add(business_id)
    data_cache.clear()
    persistence.autosave("leftovers copy", force=True)
    st.session_state[FLASH_KEY] = (
        f"Marked {name} as contacted via "
        f"{outreach.CHANNEL_LABELS.get(channel, channel)}."
    )


def _set_status(business_id: int, status: str, label: str) -> None:
    with session_scope() as session:
        business = session.get(Business, business_id)
        if business is None:
            return
        business.status = status
        name = business.name

    data_cache.clear()
    persistence.autosave("leftovers status", force=True)
    st.session_state[FLASH_KEY] = f"Marked {name} as {label}. It left the list."
    st.rerun()
