"""Outreach: choose a channel, fill the template, record what happened.

Rules this module keeps:

* A channel is used only when the business published that contact detail.
* Priority is the user's order, first channel with a value wins.
* Instagram and Facebook cannot be sent by an app, so they produce a prepared
  message plus a chat link; the user pastes and presses send. Email is sent by
  SMTP, and only when the page asks for it.
* Every attempt is logged, and a contacted business is skipped unless the user
  allows re-contact after a cooldown.
"""

from __future__ import annotations

import smtplib
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from typing import Iterable, Optional, Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from config.categories import category_label
from config.countries import country_name
from config.settings import OutreachSettings, SMTP_PASSWORD_ENV, smtp_password_secret  # noqa: F401 - re-exported
from database.models import (
    OUTREACH_CHANNELS,
    OUTREACH_COPIED,
    OUTREACH_EMAIL,
    OUTREACH_FAILED,
    OUTREACH_FACEBOOK,
    OUTREACH_INSTAGRAM,
    OUTREACH_SENT,
    Business,
    OutreachMessage,
    utcnow,
)
from leads.contacts import facebook_dm_link, instagram_dm_link

CHANNEL_LABELS: dict[str, str] = {
    OUTREACH_INSTAGRAM: "Instagram",
    OUTREACH_EMAIL: "Email",
    OUTREACH_FACEBOOK: "Facebook",
}

MANUAL_CHANNELS = {OUTREACH_INSTAGRAM, OUTREACH_FACEBOOK}

STATUS_LABELS: dict[str, str] = {
    OUTREACH_SENT: "Sent",
    OUTREACH_COPIED: "Copied & opened",
    OUTREACH_FAILED: "Failed",
}

KNOWN_PLACEHOLDERS = (
    "business",
    "city",
    "industry",
    "country",
    "website",
    "my_name",
)


class OutreachError(RuntimeError):
    """Raised when a message cannot be sent, with a readable reason."""


@dataclass(frozen=True)
class ContactRoute:
    """How one business can be reached, and whether the app can send it."""

    channel: str
    contact: str
    link: Optional[str] = None

    @property
    def manual(self) -> bool:
        return self.channel in MANUAL_CHANNELS

    @property
    def label(self) -> str:
        return CHANNEL_LABELS.get(self.channel, self.channel.title())


def route_for(business: Business, priority: Sequence[str]) -> Optional[ContactRoute]:
    """The first channel in ``priority`` that this business actually published."""
    for channel in priority:
        if channel == OUTREACH_EMAIL and business.email:
            return ContactRoute(channel=channel, contact=business.email)
        if channel == OUTREACH_INSTAGRAM and business.instagram:
            handle = business.instagram
            return ContactRoute(
                channel=channel,
                contact=f"@{handle}",
                link=instagram_dm_link(handle),
            )
        if channel == OUTREACH_FACEBOOK and business.facebook:
            return ContactRoute(
                channel=channel,
                contact=business.facebook,
                link=facebook_dm_link(business.facebook),
            )
    return None


def routes_for(
    businesses: Iterable[Business], priority: Sequence[str]
) -> dict[int, Optional[ContactRoute]]:
    return {business.id: route_for(business, priority) for business in businesses}


# --------------------------------------------------------------------- templates
def render_template(text: Optional[str], business: Business, settings: OutreachSettings) -> str:
    """Fill the template's placeholders from stored values; leave the rest."""
    if not text:
        return ""
    values = {
        "business": business.name or "",
        "city": business.city or "",
        "industry": category_label(business.category) if business.category else "",
        "country": country_name(business.country) if business.country else "",
        "website": business.website or "",
        "my_name": settings.sender_name.strip(),
    }
    rendered = str(text)
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", value)
    return rendered


def message_for(
    business: Business, channel: str, settings: OutreachSettings
) -> tuple[str, str]:
    """The subject (email only) and body for one business on one channel."""
    body_template = settings.email_body if channel == OUTREACH_EMAIL else settings.dm_body
    subject = ""
    if channel == OUTREACH_EMAIL:
        subject = render_template(settings.email_subject, business, settings)
    return subject, render_template(body_template, business, settings)


# ------------------------------------------------------------------------- email
def send_email(
    settings: OutreachSettings,
    to_email: str,
    subject: str,
    body: str,
    *,
    smtp_factory=None,
) -> None:
    """Send one plain-text email. Raises ``OutreachError`` with a reason."""
    recipient = (to_email or "").strip()
    if "@" not in recipient:
        raise OutreachError(f"Not an email address: {recipient!r}")

    password = smtp_password_secret() or settings.smtp_password
    username = settings.smtp_username.strip()
    host = settings.smtp_host.strip()
    if not host:
        raise OutreachError("No SMTP host is configured")
    if not password:
        raise OutreachError(
            "No SMTP password is configured (Settings, or STUDIOAGENT_SMTP_PASSWORD)"
        )

    sender = settings.sender_email.strip() or username
    if "@" not in sender:
        raise OutreachError("Set the email address messages are sent from")

    message = EmailMessage()
    message["From"] = formataddr((settings.sender_name.strip(), sender))
    message["To"] = recipient
    message["Subject"] = subject or "Hello"
    if settings.sender_email.strip():
        message["Reply-To"] = settings.sender_email.strip()
    message.set_content(body or "")

    factory = smtp_factory
    if factory is None:
        factory = smtplib.SMTP_SSL if settings.smtp_security == "ssl" else smtplib.SMTP

    try:
        server = factory(host, settings.smtp_port, timeout=30)
    except Exception as exc:  # noqa: BLE001 - network errors are user-facing
        raise OutreachError(f"Could not reach {host}:{settings.smtp_port}: {exc}") from exc

    try:
        if settings.smtp_security == "starttls":
            server.starttls()
            server.ehlo()
        if username:
            server.login(username, password)
        server.send_message(message)
    except OutreachError:
        raise
    except Exception as exc:  # noqa: BLE001 - SMTP failures are user-facing
        raise OutreachError(f"Sending to {recipient} failed: {exc}") from exc
    finally:
        try:
            server.quit()
        except Exception:  # noqa: BLE001 - closing must never mask the outcome
            pass


# ------------------------------------------------------------------------ guards
def can_contact(business: Business, settings: OutreachSettings, now: Optional[datetime] = None) -> bool:
    """False when this business was already messaged and may not be again yet."""
    if business.contacted_at is None:
        return True
    if settings.recontact_days <= 0:
        return False
    now = now or utcnow()
    return business.contacted_at <= now - timedelta(days=settings.recontact_days)


def _pending_email_conditions(
    settings: OutreachSettings,
    *,
    exclude_categories: Sequence[str] = (),
    without_website: bool = False,
    now: Optional[datetime] = None,
) -> list:
    """WHERE conditions shared by the pending email count and list."""
    now = now or utcnow()
    conditions = [Business.email.is_not(None), Business.email != ""]
    if without_website:
        conditions.append(or_(Business.website.is_(None), Business.website == ""))
    if settings.recontact_days <= 0:
        conditions.append(Business.contacted_at.is_(None))
    else:
        cutoff = now - timedelta(days=settings.recontact_days)
        conditions.append(
            or_(Business.contacted_at.is_(None), Business.contacted_at <= cutoff)
        )
    if exclude_categories:
        conditions.append(Business.category.notin_(list(exclude_categories)))
    return conditions


def pending_email_targets(
    session: Session,
    settings: OutreachSettings,
    *,
    exclude_categories: Sequence[str] = (),
    limit: int = 100,
    without_website: bool = False,
    now: Optional[datetime] = None,
) -> list[Business]:
    """Businesses that published an email and may be messaged now, newest first."""
    query = select(Business).where(
        *_pending_email_conditions(
            settings,
            exclude_categories=exclude_categories,
            without_website=without_website,
            now=now,
        )
    )
    return list(
        session.scalars(query.order_by(Business.id.desc()).limit(max(0, limit))).all()
    )


def pending_email_count(
    session: Session,
    settings: OutreachSettings,
    *,
    exclude_categories: Sequence[str] = (),
    without_website: bool = False,
    now: Optional[datetime] = None,
) -> int:
    """How many businesses are waiting for a first email right now."""
    query = select(func.count(Business.id)).where(
        *_pending_email_conditions(
            settings,
            exclude_categories=exclude_categories,
            without_website=without_website,
            now=now,
        )
    )
    return int(session.scalar(query) or 0)


def emails_sent_today(session: Session, now: Optional[datetime] = None) -> int:
    now = now or utcnow()
    start = datetime.combine(now.date(), datetime.min.time())
    return int(
        session.scalar(
            select(func.count(OutreachMessage.id)).where(
                OutreachMessage.channel == OUTREACH_EMAIL,
                OutreachMessage.status == OUTREACH_SENT,
                OutreachMessage.created_at >= start,
            )
        )
        or 0
    )


def log_message(
    session: Session,
    business: Business,
    route: ContactRoute,
    *,
    subject: str = "",
    body: str = "",
    status: str = OUTREACH_SENT,
    detail: Optional[str] = None,
    now: Optional[datetime] = None,
) -> OutreachMessage:
    """Record one attempt. Success also flags the business as contacted."""
    message = OutreachMessage(
        business_id=business.id,
        channel=route.channel,
        contact=route.contact,
        subject=subject or None,
        body=body or None,
        status=status,
        detail=detail,
        created_at=now or utcnow(),
    )
    session.add(message)
    if status in (OUTREACH_SENT, OUTREACH_COPIED):
        mark_contacted(session, business, route.channel, when=now)
    return message


def mark_contacted(
    session: Session,
    business: Business,
    channel: str,
    when: Optional[datetime] = None,
) -> None:
    """Flag the business as contacted and advance a new lead's status once."""
    business.contacted_at = when or utcnow()
    business.contacted_via = channel
    if business.status in (None, "", "new", "interested"):
        business.status = "contacted"


def outreach_stats(session: Session) -> dict[str, int]:
    """Counts for the Outreach page header."""
    contacted = int(
        session.scalar(
            select(func.count(Business.id)).where(Business.contacted_at.is_not(None))
        )
        or 0
    )
    rows = session.execute(
        select(OutreachMessage.status, func.count(OutreachMessage.id)).group_by(
            OutreachMessage.status
        )
    ).all()
    by_status = {status: int(count) for status, count in rows}
    return {
        "contacted": contacted,
        "sent": by_status.get(OUTREACH_SENT, 0),
        "copied": by_status.get(OUTREACH_COPIED, 0),
        "failed": by_status.get(OUTREACH_FAILED, 0),
        "sent_today": emails_sent_today(session),
    }


def recent_messages(session: Session, limit: int = 100) -> list[OutreachMessage]:
    return list(
        session.scalars(
            select(OutreachMessage)
            .order_by(OutreachMessage.created_at.desc(), OutreachMessage.id.desc())
            .limit(limit)
        ).all()
    )


def channel_contact(business: Business, channel: str) -> Optional[str]:
    if channel == OUTREACH_EMAIL:
        return business.email
    if channel == OUTREACH_INSTAGRAM:
        return business.instagram
    if channel == OUTREACH_FACEBOOK:
        return business.facebook
    return None


def channels_available(business: Business) -> list[str]:
    """Channels this business published, in the canonical order."""
    return [channel for channel in OUTREACH_CHANNELS if channel_contact(business, channel)]
