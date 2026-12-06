"""Manual lead management: statuses, favourites, tags, private notes, history.

Everything in this module is owned by the user. Discovery only ever writes the
source-provided business fields, so these values survive every later fetch and
every duplicate match.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from database.models import (
    BUSINESS_ACTIVITY_FAVORITE,
    BUSINESS_ACTIVITY_NOTE,
    BUSINESS_ACTIVITY_STATUS,
    BUSINESS_ACTIVITY_TAG,
    LEAD_STATUS_LABELS,
    LEAD_STATUSES,
    Business,
    LeadActivity,
)
from leads.manager import record_activity

logger = logging.getLogger(__name__)

#: Statuses that mean "still working on this lead" (used for summaries).
ACTIVE_STATUSES: tuple[str, ...] = ("interested", "contacted", "replied")
#: Statuses that close a lead either way.
CLOSED_STATUSES: tuple[str, ...] = ("client", "not_interested", "archived")

MAX_TAGS_PER_LEAD = 20
MAX_TAG_LENGTH = 40
TAG_SEPARATOR = ", "

ACTIVITY_LABELS: dict[str, str] = {
    BUSINESS_ACTIVITY_STATUS: "Status",
    BUSINESS_ACTIVITY_NOTE: "Note",
    BUSINESS_ACTIVITY_TAG: "Tags",
    BUSINESS_ACTIVITY_FAVORITE: "Favourite",
}


@dataclass(frozen=True)
class LeadStats:
    """Counts of manually managed lead states."""

    total: int
    favourites: int
    tagged: int
    with_notes: int
    active: int
    clients: int
    by_status: dict[str, int]


# ------------------------------------------------------------------- validation
def validate_status(status: str) -> str:
    """Return a valid lead status, raising ValueError otherwise."""
    value = (status or "").strip().lower()
    if value not in LEAD_STATUSES:
        allowed = ", ".join(LEAD_STATUSES)
        raise ValueError(f"Unknown lead status {status!r}. Use one of: {allowed}.")
    return value


def status_label(status: Optional[str]) -> str:
    if not status:
        return "Unknown"
    return LEAD_STATUS_LABELS.get(status, status.replace("_", " ").title())


def activity_label(activity_type: Optional[str]) -> str:
    if not activity_type:
        return "Update"
    return ACTIVITY_LABELS.get(activity_type, activity_type.replace("_", " ").title())


def normalize_tag(tag: str) -> str:
    """Lower-case, single-spaced tag; commas separate tags and are not allowed."""
    cleaned = " ".join(str(tag).replace(",", " ").split()).lower()
    if not cleaned:
        raise ValueError("A tag cannot be empty.")
    if len(cleaned) > MAX_TAG_LENGTH:
        raise ValueError(f"Tags are limited to {MAX_TAG_LENGTH} characters.")
    return cleaned


def parse_tags(raw: str | Iterable[str] | None) -> list[str]:
    """Turn user input (comma separated text or a sequence) into clean tags."""
    if raw is None:
        return []
    parts: Iterable[str] = raw.split(",") if isinstance(raw, str) else raw

    tags: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if part is None or not str(part).strip():
            continue
        tag = normalize_tag(part)
        if tag not in seen:
            seen.add(tag)
            tags.append(tag)

    if len(tags) > MAX_TAGS_PER_LEAD:
        raise ValueError(f"A lead can have at most {MAX_TAGS_PER_LEAD} tags.")
    return tags


def serialize_tags(tags: Sequence[str]) -> Optional[str]:
    return TAG_SEPARATOR.join(tags) if tags else None


def tags_of(business: Business) -> list[str]:
    """Tags stored on a business, parsed defensively."""
    if not business.tags:
        return []
    try:
        return parse_tags(business.tags)
    except ValueError:  # pragma: no cover - only reachable with corrupt data
        return [tag.strip() for tag in business.tags.split(",") if tag.strip()]


def tag_condition(tag: str):
    """SQL clause matching one whole tag in the comma separated column."""
    value = normalize_tag(tag)
    return or_(
        Business.tags == value,
        Business.tags.like(f"{value}, %"),
        Business.tags.like(f"%, {value}"),
        Business.tags.like(f"%, {value}, %"),
    )


# ---------------------------------------------------------------- manual edits
def set_status(session: Session, business: Business, status: str) -> bool:
    """Change the lead status and record it. Returns True when it changed."""
    new_status = validate_status(status)
    previous = business.status
    if new_status == previous:
        return False

    business.status = new_status
    record_activity(
        session,
        business,
        BUSINESS_ACTIVITY_STATUS,
        f"{status_label(previous)} → {status_label(new_status)}",
    )
    return True


def set_favorite(session: Session, business: Business, favorite: bool) -> bool:
    """Mark or unmark a lead as a favourite. Returns True when it changed."""
    value = bool(favorite)
    if bool(business.is_favorite) == value:
        return False

    business.is_favorite = value
    record_activity(
        session,
        business,
        BUSINESS_ACTIVITY_FAVORITE,
        "Marked as favourite" if value else "Removed from favourites",
    )
    return True


def toggle_favorite(session: Session, business: Business) -> bool:
    """Flip the favourite flag and return the new value."""
    set_favorite(session, business, not bool(business.is_favorite))
    return bool(business.is_favorite)


def set_tags(session: Session, business: Business, raw: str | Iterable[str] | None) -> bool:
    """Replace the lead's tags (comma separated text or a sequence)."""
    tags = parse_tags(raw)
    stored = serialize_tags(tags)
    if (business.tags or None) == stored:
        return False

    business.tags = stored
    record_activity(
        session,
        business,
        BUSINESS_ACTIVITY_TAG,
        f"Tags: {', '.join(tags)}" if tags else "Tags cleared",
    )
    return True


def set_notes(session: Session, business: Business, notes: Optional[str]) -> bool:
    """Replace the private note. Blank input clears it. Returns True when changed."""
    cleaned = (notes or "").strip()
    value = cleaned or None
    previous = business.notes or None
    if previous == value:
        return False

    business.notes = value
    if value is None:
        description = "Note cleared"
    elif previous is None:
        description = "Note added"
    else:
        description = "Note updated"
    record_activity(session, business, BUSINESS_ACTIVITY_NOTE, description)
    return True


# -------------------------------------------------------------------- queries
def activity_for(session: Session, business_id: int, limit: int = 50) -> list[LeadActivity]:
    """Manual change history for one lead, newest first."""
    return list(
        session.scalars(
            select(LeadActivity)
            .where(LeadActivity.business_id == business_id)
            .order_by(LeadActivity.created_at.desc(), LeadActivity.id.desc())
            .limit(limit)
        )
    )


def known_tags(session: Session) -> list[str]:
    """Every tag in use, sorted, for filter menus."""
    rows = session.scalars(
        select(Business.tags).where(Business.tags.is_not(None), Business.tags != "")
    ).all()
    found: set[str] = set()
    for row in rows:
        found.update(parse_tags(row))
    return sorted(found)


def lead_stats(session: Session) -> LeadStats:
    """Manual lead-state counts used by the dashboard and later analytics."""
    total = int(session.scalar(select(func.count(Business.id))) or 0)
    favourites = int(
        session.scalar(
            select(func.count(Business.id)).where(Business.is_favorite.is_(True))
        )
        or 0
    )
    tagged = int(
        session.scalar(
            select(func.count(Business.id)).where(
                Business.tags.is_not(None), Business.tags != ""
            )
        )
        or 0
    )
    with_notes = int(
        session.scalar(
            select(func.count(Business.id)).where(
                Business.notes.is_not(None), Business.notes != ""
            )
        )
        or 0
    )
    active = int(
        session.scalar(
            select(func.count(Business.id)).where(Business.status.in_(ACTIVE_STATUSES))
        )
        or 0
    )
    clients = int(
        session.scalar(
            select(func.count(Business.id)).where(Business.status == "client")
        )
        or 0
    )
    by_status = {
        str(status): int(count)
        for status, count in session.execute(
            select(Business.status, func.count(Business.id)).group_by(Business.status)
        ).all()
    }
    return LeadStats(
        total=total,
        favourites=favourites,
        tagged=tagged,
        with_notes=with_notes,
        active=active,
        clients=clients,
        by_status=by_status,
    )
