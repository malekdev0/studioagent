"""Outreach page: pick businesses, fill the template, send or copy.

Email is the only channel this app can send by itself. Instagram and Facebook
forbid unsolicited messages from apps, so those channels prepare the message and
open the chat: the user copies it (the copy icon on the message box) and presses
send. Nothing ever leaves the app without the user ticking the businesses and
confirming the batch.
"""

from __future__ import annotations

import hashlib
import time
from typing import Sequence

import pandas as pd
import streamlit as st
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from config.categories import category_label
from config.countries import country_name
from config.settings import AppSettings, OutreachSettings, load_settings, save_settings
from dashboard import cache as data_cache
from dashboard import components as ui
from dashboard.filters import hide_excluded
from database.connection import session_scope
from database.models import (
    LEAD_STATUS_LABELS,
    LEAD_STATUSES,
    OUTREACH_COPIED,
    OUTREACH_EMAIL,
    OUTREACH_FACEBOOK,
    OUTREACH_FAILED,
    OUTREACH_INSTAGRAM,
    OUTREACH_SENT,
    Business,
)
from inspection.service import WebsiteInspectionService
from inspection.website_checker import WebsiteChecker
from services import outreach, persistence

SELECTION_KEY = "outreach_selection"
FLASH_KEY = "outreach_flash"
OPENED_KEY = "outreach_opened"
CHANNEL_FILTER_KEY = "outreach_manual_channel"
GRID_KEY_PREFIX = "outreach_grid_"
IDENTITY_KEY_PREFIX = "outreach_identity_"

# Identity fields, saved as soon as one of them changes.
IDENTITY_FIELDS: tuple[tuple[str, str, str], ...] = (
    (
        "sender_name",
        "Your name",
        "Used by {my_name} in the templates and in the email signature.",
    ),
    (
        "sender_email",
        "Your email address",
        "Replies go here. It is also the From address when the SMTP login differs.",
    ),
    (
        "sender_instagram",
        "Your Instagram handle",
        "Without the @. Optional.",
    ),
    (
        "sender_facebook",
        "Your Facebook page URL",
        "Optional.",
    ),
)

# The grid stays responsive; "select all matching" still covers every match.
VISIBLE_LIMIT = 300
MATCH_LIMIT = 5000
MANUAL_LIST_LIMIT = 25

CONTACTED_FILTERS = [
    "Any",
    "Not contacted",
    "Contacted",
    "Contacted by email",
    "Contacted by Instagram",
    "Contacted by Facebook",
]


def render(session: Session) -> None:
    settings = load_settings(session)
    flash = st.session_state.pop(FLASH_KEY, None)

    ui.page_header(
        "Outreach",
        "Pick the businesses you want to contact, review the message, then send or "
        "copy it. Email is sent from your own mailbox; Instagram and Facebook open a "
        "chat with the message ready to paste. Nothing is ever sent automatically.",
    )
    if flash:
        st.success(flash)

    queue_tab, setup_tab, history_tab = st.tabs(["Queue", "Setup", "History"])
    with queue_tab:
        _render_queue(session, settings)
    with setup_tab:
        _render_setup(session, settings)
    with history_tab:
        _render_history(session, settings)


# ----------------------------------------------------------------------- queue
def _render_queue(session: Session, settings: AppSettings) -> None:
    o = settings.outreach
    ui.section(
        "Choose who to contact",
        "Filter the list, tick the businesses (or select every match), then review "
        "before anything is sent.",
    )

    _render_contact_scan(session, settings)

    facets = data_cache.database_facets(data_cache.current_db())
    with st.form("outreach_filters"):
        col1, col2, col3 = st.columns([2.2, 1, 1])
        with col1:
            search = st.text_input(
                "Search",
                placeholder="Business name, city, address or tag",
                key="outreach_search",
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

        col4, col5, col6 = st.columns([1, 1, 1])
        with col4:
            lead_status = st.selectbox(
                "Lead status",
                ["All"] + list(LEAD_STATUSES),
                format_func=lambda value: "All statuses"
                if value == "All"
                else LEAD_STATUS_LABELS.get(value, value),
            )
        with col5:
            contacted = st.selectbox("Contacted", CONTACTED_FILTERS)
        with col6:
            only_reachable = st.checkbox(
                "Only businesses with a contact",
                value=True,
                help="Hides businesses that published no email, Instagram handle or "
                "Facebook page.",
            )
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
                Business.email.ilike(term),
                Business.instagram.ilike(term),
                Business.facebook.ilike(term),
            )
        )
    if country != "All":
        query = query.where(Business.country == country)
    if category != "All":
        query = query.where(Business.category == category)
    if lead_status != "All":
        query = query.where(Business.status == lead_status)
    if contacted == "Not contacted":
        query = query.where(Business.contacted_at.is_(None))
    elif contacted == "Contacted":
        query = query.where(Business.contacted_at.is_not(None))
    elif contacted == "Contacted by email":
        query = query.where(Business.contacted_via == OUTREACH_EMAIL)
    elif contacted == "Contacted by Instagram":
        query = query.where(Business.contacted_via == "instagram")
    elif contacted == "Contacted by Facebook":
        query = query.where(Business.contacted_via == "facebook")

    matched = list(
        session.scalars(
            query.order_by(Business.contacted_at.asc().nulls_first(), Business.id.desc())
            .limit(MATCH_LIMIT)
        ).all()
    )
    routes = outreach.routes_for(matched, o.priority)
    if only_reachable:
        matched = [business for business in matched if routes.get(business.id) is not None]

    if not matched:
        ui.empty_state(
            "No businesses match",
            "Change the filters, or let the autopilot discover more. A business needs a "
            "published email, Instagram handle or Facebook page before it can appear here.",
        )
        return

    matched_ids = {business.id for business in matched}
    if len(matched) == MATCH_LIMIT:
        st.caption(
            f"Showing the first {MATCH_LIMIT:,} matches. Narrow the filters to select the rest."
        )

    _render_selection_controls(matched, matched_ids)

    visible = matched[:VISIBLE_LIMIT]
    if len(matched) > VISIBLE_LIMIT:
        st.caption(
            f"The table shows the first {VISIBLE_LIMIT} matches; the buttons above act on "
            f"all {len(matched):,}."
        )
    selected = set(st.session_state.get(SELECTION_KEY, set()))
    frame = pd.DataFrame(
        [queue_row(business, routes.get(business.id), business.id in selected)
         for business in visible],
        index=[business.id for business in visible],
    )

    grid_key = _grid_key(search, country, category, lead_status, contacted, only_reachable)
    edited = st.data_editor(
        frame,
        key=grid_key,
        hide_index=True,
        use_container_width=True,
        column_config={
            "Send": st.column_config.CheckboxColumn(
                "Send", width="small", help="Tick the businesses to contact."
            ),
            "Contact": st.column_config.TextColumn(width="medium"),
        },
        disabled=["Business", "Industry", "City", "Method", "Contact", "Lead status"],
    )

    # Keep hidden selections, apply the ticks the user made in this view.
    previous = set(st.session_state.get(SELECTION_KEY, set()))
    visible_ids = {business.id for business in visible}
    checked = {
        int(business_id)
        for business_id in edited.index
        if bool(edited.loc[business_id, "Send"])
    }
    st.session_state[SELECTION_KEY] = (previous - visible_ids) | checked

    _render_send_panel(session, settings)


def queue_row(business: Business, route, selected: bool) -> dict:
    """One row of the queue table.

    A business that published no contact detail has no route; it is listed as
    *No contact* rather than skipped, so unticking the reachable-only filter
    never breaks the table.
    """
    return {
        "Send": bool(selected),
        "Business": business.name,
        "Industry": category_label(business.category),
        "City": business.city or "",
        "Method": route.label if route is not None else "No contact",
        "Contact": route.contact if route is not None else "",
        "Lead status": LEAD_STATUS_LABELS.get(business.status, business.status),
    }


def _render_contact_scan(session: Session, settings: AppSettings) -> None:
    """Fill in contacts for records stored before this feature existed."""
    with st.expander("Missing contact details on older records?", expanded=False):
        st.caption(
            "Contacts are captured when a business is discovered and when its website "
            "is checked. Businesses stored earlier can be checked again now: this reads "
            "up to "
            f"{settings.inspection.max_sites_per_run} website(s) and stores any email, "
            "Instagram or Facebook link they publish. It respects robots.txt and never "
            "sends anything."
        )
        if st.button("Check websites for contact details now", key="outreach_scan"):
            with st.spinner("Checking websites…"):
                service = WebsiteInspectionService(
                    WebsiteChecker(settings.inspection), settings.inspection
                )
                try:
                    result = service.run(
                        session,
                        force=True,
                        limit=settings.inspection.max_sites_per_run,
                        exclude_categories=settings.discovery.excluded_categories,
                    )
                except Exception as exc:  # noqa: BLE001 - show the reason, never crash
                    st.error(f"The check could not run: {exc}")
                    return
                finally:
                    service.close()
            data_cache.clear()
            persistence.autosave("contact scan", force=True)
            st.session_state[FLASH_KEY] = (
                f"Checked {result.sites_inspected} website(s) for contact details."
            )
            st.rerun()


def _grid_key(*parts) -> str:
    signature = hashlib.sha1(repr(parts).encode("utf-8")).hexdigest()[:10]
    return f"{GRID_KEY_PREFIX}{signature}"


def _reset_grid() -> None:
    """Drop the table's widget state so it rebuilds from the new selection."""
    for key in [key for key in st.session_state.keys() if str(key).startswith(GRID_KEY_PREFIX)]:
        st.session_state.pop(key, None)


def _render_selection_controls(matched: Sequence[Business], matched_ids: set[int]) -> None:
    selected = set(st.session_state.get(SELECTION_KEY, set()))
    col1, col2, col3 = st.columns([1.4, 1, 2])
    if col1.button(
        f"Select all {len(matched_ids):,} matching",
        key="outreach_select_all",
        use_container_width=True,
    ):
        st.session_state[SELECTION_KEY] = (selected - matched_ids) | matched_ids
        _reset_grid()
        st.rerun()
    if col2.button("Clear selection", key="outreach_clear", use_container_width=True):
        st.session_state[SELECTION_KEY] = set()
        _reset_grid()
        st.rerun()
    missing = len(selected - matched_ids)
    caption = f"{len(selected):,} selected"
    if missing:
        caption += f" · {missing:,} outside the current filter"
    col3.markdown(f"**{caption}**")


def _render_send_panel(session: Session, settings: AppSettings) -> None:
    o = settings.outreach
    selected_ids = set(st.session_state.get(SELECTION_KEY, set()))
    if not selected_ids:
        ui.note("Tick businesses in the table, or use Select all, to build the batch.")
        return

    businesses = list(
        session.scalars(
            select(Business)
            .where(Business.id.in_(selected_ids))
            .order_by(Business.contacted_at.asc().nulls_first(), Business.id.desc())
        ).all()
    )
    # Resolved from stored contacts, so a selection made under another filter still
    # knows how it would be reached.
    chosen = [(business, outreach.route_for(business, o.priority)) for business in businesses]
    email_targets = [
        business
        for business, route in chosen
        if route is not None and route.channel == OUTREACH_EMAIL
    ]
    manual_targets = [
        (business, route)
        for business, route in chosen
        if route is not None and route.manual
    ]
    no_contact = [business for business, route in chosen if route is None]

    blocked = [business for business in email_targets if not outreach.can_contact(business, o)]
    sendable = [business for business in email_targets if outreach.can_contact(business, o)]
    sent_today = outreach.emails_sent_today(session)
    remaining_today = max(0, o.daily_limit - sent_today)
    batch = sendable[:remaining_today]

    ui.section("Review the batch", "Nothing is sent until you confirm it below")
    ui.metrics(
        [
            ("Selected", f"{len(selected_ids):,}", "Businesses ticked"),
            ("Emails", f"{len(email_targets):,}", "Sent by the app"),
            ("Copy & open", f"{len(manual_targets):,}", "Instagram / Facebook"),
            ("No contact", f"{len(no_contact):,}", "Skipped, never guessed"),
        ]
    )

    if blocked:
        st.caption(
            f"{len(blocked)} already contacted business(es) will be skipped. Change "
            "\"Re-contact after\" in Setup if you want to message them again."
        )
    if len(batch) < len(sendable):
        st.caption(
            f"Today's limit allows {remaining_today} more email(s) "
            f"({sent_today} of {o.daily_limit} already sent). The rest stay selected."
        )
    if no_contact:
        names = ", ".join(business.name for business in no_contact[:5])
        st.caption(f"No contact details, skipped: {names}")

    if email_targets:
        if not o.email_ready:
            st.warning(
                "Email is not configured yet. Open Setup and add your SMTP host, "
                "username and app password (or the STUDIOAGENT_SMTP_PASSWORD secret)."
            )
        confirmed = st.checkbox(
            f"I checked these {len(email_targets)} businesses and want to email them.",
            key="outreach_confirm",
        )
        can_send = bool(batch) and confirmed and o.email_ready
        if st.button(
            f"Send {len(batch)} email(s) now" if batch else "Nothing to send today",
            type="primary",
            disabled=not can_send,
        ):
            _send_emails(session, settings, batch)

    if manual_targets:
        _render_manual_list(session, settings, manual_targets)


def _render_manual_list(
    session: Session,
    settings: AppSettings,
    manual_targets: list,
) -> None:
    o = settings.outreach
    ui.section(
        "Copy & send yourself",
        "Instagram and Facebook do not allow an app to start a conversation. Copy the "
        "message, open the chat, paste it and press send.",
    )
    choice = st.radio(
        "Show",
        ["All", "Instagram", "Facebook"],
        horizontal=True,
        key=CHANNEL_FILTER_KEY,
        help="Show only one channel, or both.",
    )
    wanted = {"Instagram": OUTREACH_INSTAGRAM, "Facebook": OUTREACH_FACEBOOK}.get(
        choice
    )
    opened: set[int] = st.session_state.setdefault(OPENED_KEY, set())

    # Opening the chat marks the business as contacted. It stays visible for
    # this session so the message can still be copied, and leaves the list
    # when the page is loaded again.
    visible = [
        (business, route)
        for business, route in manual_targets
        if (wanted is None or route.channel == wanted)
        and (outreach.can_contact(business, o) or business.id in opened)
    ]
    st.caption(
        f"{len(visible)} of {len(manual_targets)} business(es) to open by hand. "
        "Each one leaves the list once you open its chat."
    )

    for business, route in visible[:MANUAL_LIST_LIMIT]:
        subject, body = outreach.message_for(business, route.channel, o)
        with st.container(border=True):
            head = st.columns([3, 1.2])
            head[0].markdown(
                f"**{business.name}** — {route.label} · `{route.contact}`"
            )
            if route.link:
                head[1].link_button(
                    f"Open {route.label}",
                    route.link,
                    use_container_width=True,
                    on_click=_mark_opened,
                    args=(business.id, route.channel, subject, body),
                )
            else:  # pragma: no cover - every manual route carries a link
                if head[1].button(
                    "Mark as contacted",
                    key=f"outreach_mark_{business.id}",
                    use_container_width=True,
                ):
                    _mark_opened(business.id, route.channel, subject, body)
                    st.rerun()
            if business.id in opened:
                st.caption(
                    "Opened — marked as contacted. Copy the message below if you "
                    "still need it."
                )
            st.code(body, language=None)
            st.caption(
                "Copy it with the icon in the corner of the box, then paste it in the chat."
            )
    if len(visible) > MANUAL_LIST_LIMIT:
        st.caption(
            f"Showing the first {MANUAL_LIST_LIMIT} of {len(visible)}. Send these, "
            "then the list continues."
        )


def _mark_opened(business_id: int, channel: str, subject: str, body: str) -> None:
    """Log an opened chat and flag the business as contacted.

    Runs as the ``on_click`` callback of the Open button, so the click that
    opens Instagram or Facebook also records the message.
    """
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
    persistence.autosave("outreach copy", force=True)
    st.session_state[FLASH_KEY] = (
        f"Marked {name} as contacted via {outreach.CHANNEL_LABELS.get(channel, channel)}."
    )


# ------------------------------------------------------------------- sending
def _send_emails(
    session: Session,
    settings: AppSettings,
    targets: list[Business],
) -> None:
    o = settings.outreach
    sent = failed = 0
    errors: list[str] = []
    progress = st.progress(0.0, text=f"Emailing 0 of {len(targets)}")
    for index, business in enumerate(targets, start=1):
        route = outreach.route_for(business, o.priority)
        if route is None:  # pragma: no cover - batch is built from routes only
            continue
        subject, body = outreach.message_for(business, route.channel, o)
        try:
            outreach.send_email(o, route.contact, subject, body)
        except Exception as exc:  # noqa: BLE001 - one failure must not stop the batch
            outreach.log_message(
                session,
                business,
                route,
                subject=subject,
                body=body,
                status=OUTREACH_FAILED,
                detail=str(exc),
            )
            session.commit()
            failed += 1
            errors.append(f"{business.name}: {exc}")
        else:
            outreach.log_message(
                session,
                business,
                route,
                subject=subject,
                body=body,
                status=OUTREACH_SENT,
            )
            session.commit()
            sent += 1
        progress.progress(
            index / len(targets), text=f"Emailed {sent} of {len(targets)}"
        )
        if index < len(targets) and o.min_seconds_between_sends:
            time.sleep(o.min_seconds_between_sends)

    data_cache.clear()
    persistence.autosave("outreach email", force=True)
    message = f"Sent {sent} email(s)."
    if failed:
        message += f" {failed} failed — {errors[0][:300]}"
    st.session_state[FLASH_KEY] = message
    st.session_state[SELECTION_KEY] = set(st.session_state.get(SELECTION_KEY, set())) - {
        business.id for business in targets
    }
    _reset_grid()
    st.rerun()


# ----------------------------------------------------------------------- setup
def _render_setup(session: Session, settings: AppSettings) -> None:
    o = settings.outreach

    ui.section(
        "Your identity",
        "Entered once: each field saves itself and comes back with your database",
    )
    for field, label, help_text in IDENTITY_FIELDS:
        st.text_input(
            label,
            value=getattr(o, field),
            key=f"{IDENTITY_KEY_PREFIX}{field}",
            help=help_text,
            on_change=_identity_changed,
        )
    st.caption(
        "No Save button needed — the value is stored when you leave the field. It is "
        "kept in your database, so a restart or redeploy brings it back."
    )

    ui.section(
        "Channel priority",
        "The first channel a business has is the one used. Reorder with the arrows.",
    )
    priority = list(o.priority)
    for index, channel in enumerate(priority):
        col1, col2, col3 = st.columns([4, 0.6, 0.6])
        col1.markdown(
            f"**{index + 1}. {outreach.CHANNEL_LABELS[channel]}**"
            + (" — opens a chat for you to paste" if channel in outreach.MANUAL_CHANNELS else " — sent by the app")
        )
        if col2.button(
            "▲",
            key=f"outreach_priority_up_{channel}",
            disabled=index == 0,
            use_container_width=True,
        ):
            priority[index - 1], priority[index] = priority[index], priority[index - 1]
            _save_outreach(
                session, settings, {"priority": priority}, "Channel priority updated."
            )
        if col3.button(
            "▼",
            key=f"outreach_priority_down_{channel}",
            disabled=index == len(priority) - 1,
            use_container_width=True,
        ):
            priority[index + 1], priority[index] = priority[index], priority[index + 1]
            _save_outreach(
                session, settings, {"priority": priority}, "Channel priority updated."
            )

    ui.section("Email sending", "Any SMTP mailbox or relay — Gmail, your domain, or a free relay")
    with st.form("outreach_smtp"):
        col1, col2 = st.columns([3, 1])
        with col1:
            smtp_host = st.text_input(
                "SMTP host",
                value=o.smtp_host,
                help="smtp.gmail.com for Gmail, your host's smtp. address for a domain "
                "mailbox, or a free relay such as smtp-relay.brevo.com or "
                "mail.smtp2go.com — any provider that speaks SMTP works.",
            )
        with col2:
            smtp_port = st.number_input(
                "Port", min_value=1, max_value=65535, value=int(o.smtp_port)
            )
        col3, col4 = st.columns(2)
        with col3:
            smtp_username = st.text_input(
                "SMTP username",
                value=o.smtp_username,
                help="Usually the full email address of the mailbox.",
            )
        with col4:
            smtp_security = st.selectbox(
                "Connection",
                ["ssl", "starttls", "none"],
                index=["ssl", "starttls", "none"].index(o.smtp_security),
                format_func=lambda value: {
                    "ssl": "SSL (port 465)",
                    "starttls": "STARTTLS (port 587)",
                    "none": "No encryption",
                }[value],
            )
        smtp_password = st.text_input(
            "SMTP password or key",
            value=o.smtp_password,
            type="password",
            help="The mailbox password, a provider app password, or a relay's SMTP key. "
            "Stored in this database; the STUDIOAGENT_SMTP_PASSWORD secret overrides it.",
        )
        col5, col6, col7 = st.columns(3)
        with col5:
            daily_limit = st.number_input(
                "Emails per day", min_value=1, max_value=200, value=int(o.daily_limit)
            )
        with col6:
            min_gap = st.number_input(
                "Seconds between sends",
                min_value=0,
                max_value=600,
                value=int(o.min_seconds_between_sends),
            )
        with col7:
            recontact_days = st.number_input(
                "Re-contact after (days)",
                min_value=0,
                max_value=3650,
                value=int(o.recontact_days),
                help="0 means a business is never messaged twice.",
            )
        if st.form_submit_button("Save email settings", type="primary"):
            _save_outreach(
                session,
                settings,
                {
                    "smtp_host": smtp_host,
                    "smtp_port": int(smtp_port),
                    "smtp_username": smtp_username,
                    "smtp_password": smtp_password,
                    "smtp_security": smtp_security,
                    "daily_limit": int(daily_limit),
                    "min_seconds_between_sends": int(min_gap),
                    "recontact_days": int(recontact_days),
                },
                "Email settings are saved.",
            )

    if o.email_ready:
        if st.button("Send a test email to myself"):
            recipient = o.sender_email.strip() or o.smtp_username.strip()
            try:
                outreach.send_email(
                    o,
                    recipient,
                    "StudioAgent test message",
                    "This is a test from StudioAgent. If you can read this, email "
                    "outreach is configured correctly.",
                )
            except Exception as exc:  # noqa: BLE001 - show the reason, never crash
                st.error(f"The test email could not be sent: {exc}")
            else:
                st.success(f"Test email sent to {recipient}.")
    else:
        st.caption(
            "Add the SMTP host, username and password (or relay key) to enable sending. "
            "The test button appears once those are complete. No app passwords on your "
            "Google account? Use a free relay instead — see the README table."
        )

    ui.section("Message templates", "Placeholders: {business} {city} {industry} {my_name}")
    with st.form("outreach_templates"):
        subject = st.text_input("Email subject", value=o.email_subject)
        email_body = st.text_area("Email body", value=o.email_body, height=220)
        dm_body = st.text_area(
            "Instagram / Facebook message", value=o.dm_body, height=180
        )
        if st.form_submit_button("Save templates", type="primary"):
            _save_outreach(
                session,
                settings,
                {
                    "email_subject": subject,
                    "email_body": email_body,
                    "dm_body": dm_body,
                },
                "Templates are saved.",
            )

    sample = session.scalar(select(Business).order_by(Business.id.desc()).limit(1))
    if sample is not None:
        sample_subject, sample_body = outreach.message_for(sample, OUTREACH_EMAIL, o)
        st.caption(f"Preview for {sample.name}")
        st.code(f"Subject: {sample_subject}\n\n{sample_body}", language=None)


def save_identity(session: Session, values: dict) -> AppSettings:
    """Store the identity fields, leaving every other outreach setting alone.

    Raises ``ValidationError`` for a value that cannot be stored (an email
    address without an @, for instance), so the previous value stays.
    """
    settings = load_settings(session)
    updates = {
        field: str(values[field]).strip()
        for field, _, _ in IDENTITY_FIELDS
        if field in values
    }
    merged = OutreachSettings.model_validate(
        {**settings.outreach.model_dump(), **updates}
    )
    new_settings = AppSettings.model_validate(
        {**settings.model_dump(), "outreach": merged.model_dump()}
    )
    save_settings(session, new_settings)
    return new_settings


def _identity_changed() -> None:
    """Persist the identity fields the moment one of them changes."""
    values = {
        field: st.session_state.get(f"{IDENTITY_KEY_PREFIX}{field}", "")
        for field, _, _ in IDENTITY_FIELDS
    }
    try:
        with session_scope() as session:
            save_identity(session, values)
    except Exception as exc:  # noqa: BLE001 - explain in place, never lose the app
        st.toast(f"Not saved yet: {exc}", icon="⚠️")
        return
    data_cache.clear()
    persistence.autosave("identity", force=True)
    st.toast("Contact details saved", icon="✅")


def _save_outreach(
    session: Session,
    settings: AppSettings,
    updates: dict,
    message: str,
) -> None:
    try:
        outreach_settings = OutreachSettings.model_validate(
            {**settings.outreach.model_dump(), **updates}
        )
        new_settings = AppSettings.model_validate(
            {**settings.model_dump(), "outreach": outreach_settings.model_dump()}
        )
    except Exception as exc:  # noqa: BLE001 - explain a bad value in place
        st.error(f"That value cannot be saved: {exc}")
        return

    save_settings(session, new_settings)
    data_cache.clear()
    persistence.autosave("outreach settings", force=True)
    st.session_state[FLASH_KEY] = message
    st.rerun()


# --------------------------------------------------------------------- history
def _render_history(session: Session, settings: AppSettings) -> None:
    o = settings.outreach
    stats = outreach.outreach_stats(session)
    ui.section("Outreach history", "Every message this app sent or prepared")
    ui.metrics(
        [
            ("Contacted", f"{stats['contacted']:,}", "Businesses messaged"),
            ("Emails sent", f"{stats['sent']:,}", "All time"),
            ("Copied & opened", f"{stats['copied']:,}", "Sent by you"),
            ("Failed", f"{stats['failed']:,}", "See the detail"),
            ("Today", f"{stats['sent_today']:,} / {o.daily_limit}", "Daily email limit"),
        ]
    )

    messages = outreach.recent_messages(session, limit=200)
    if not messages:
        ui.empty_state(
            "Nothing sent yet",
            "Send an email or mark a copied message in the Queue tab and it appears here.",
        )
        return

    frame = pd.DataFrame(
        [
            {
                "When (UTC)": message.created_at.strftime("%Y-%m-%d %H:%M"),
                "Business": message.business.name if message.business else "—",
                "Channel": outreach.CHANNEL_LABELS.get(
                    message.channel, message.channel.title()
                ),
                "Contact": message.contact or "",
                "Status": outreach.STATUS_LABELS.get(message.status, message.status.title()),
                "Detail": (message.detail or "")[:200],
            }
            for message in messages
        ]
    )
    st.dataframe(frame, use_container_width=True, hide_index=True)
