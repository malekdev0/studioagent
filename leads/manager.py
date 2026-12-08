"""Persistence and duplicate detection for discovered businesses."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models import Business, utcnow
from discovery.sources.base import RawBusiness
from leads.normalize import (
    clean_website,
    normalize_address,
    normalize_city,
    normalize_name,
    website_domain,
)

logger = logging.getLogger(__name__)

OUTCOME_CREATED = "created"
OUTCOME_UPDATED = "updated"
OUTCOME_DUPLICATE = "duplicate"


@dataclass
class UpsertResult:
    outcome: str
    business: Business


class LeadManager:
    """Normalises, de-duplicates and stores businesses from any source."""

    def __init__(self, session: Session) -> None:
        self.session = session

    # ------------------------------------------------------------- public API
    def upsert(self, raw: RawBusiness) -> UpsertResult:
        if not (raw.name or "").strip():
            raise ValueError("A business name is required")

        existing = self.find_by_source_record(raw.source, raw.source_id)
        if existing is not None:
            self._apply(existing, raw)
            self.session.flush()
            return UpsertResult(OUTCOME_UPDATED, existing)

        duplicate = self.find_duplicate(raw)
        if duplicate is not None:
            # Already known under another source record: never create a second
            # row and never overwrite manually managed lead data.
            return UpsertResult(OUTCOME_DUPLICATE, duplicate)

        business = Business(
            name=raw.name.strip(),
            name_normalized=normalize_name(raw.name) or normalize_text_fallback(raw.name),
            source=raw.source,
            source_id=str(raw.source_id),
            status="new",
            discovered_at=utcnow(),
            last_updated_at=utcnow(),
        )
        self._apply(business, raw)
        self.session.add(business)
        self.session.flush()
        return UpsertResult(OUTCOME_CREATED, business)

    def find_by_source_record(self, source: str, source_id: str) -> Optional[Business]:
        return self.session.scalar(
            select(Business).where(
                Business.source == source, Business.source_id == str(source_id)
            )
        )

    def find_duplicate(self, raw: RawBusiness) -> Optional[Business]:
        """Return an existing business that is the same real-world business."""
        name_normalized = normalize_name(raw.name)
        if not name_normalized:
            return None

        candidates: list[Business] = []

        # Same normalized name first (bounded by country when known).
        name_query = select(Business).where(Business.name_normalized == name_normalized)
        if raw.country:
            name_query = name_query.where(Business.country == raw.country.upper())
        candidates.extend(self.session.scalars(name_query.limit(50)).all())

        # Same website domain is a strong signal, so look those up too.
        domain = website_domain(raw.website)
        if domain:
            candidates.extend(
                self.session.scalars(
                    select(Business).where(Business.website_domain == domain).limit(50)
                ).all()
            )

        seen: set[int] = set()
        for candidate in candidates:
            if candidate.id in seen:
                continue
            seen.add(candidate.id)
            if self._is_same_business(raw, candidate, domain):
                return candidate
        return None

    # ---------------------------------------------------------------- helpers
    def _is_same_business(
        self, raw: RawBusiness, candidate: Business, domain: Optional[str]
    ) -> bool:
        raw_name = normalize_name(raw.name)
        raw_city = normalize_city(raw.city)
        candidate_city = normalize_city(candidate.city)

        names_equal = bool(raw_name) and raw_name == candidate.name_normalized
        cities_equal = bool(raw_city) and raw_city == candidate_city
        cities_known = bool(raw_city) and bool(candidate_city)
        countries_compatible = (
            not raw.country
            or not candidate.country
            or raw.country.upper() == candidate.country.upper()
        )

        raw_address = normalize_address(raw.address)
        same_address = bool(raw_address) and raw_address == candidate.address_normalized

        if not countries_compatible:
            return False

        # Rule 1: identical name + confirmed identical address.
        if names_equal and same_address:
            return True

        # Rule 2: identical name + identical city. A shared name alone is never
        # enough -- different cities are different businesses.
        if names_equal and cities_equal:
            return True

        # Rule 3: identical name, identical website domain and no contradicting
        # location information (branches in different cities stay separate).
        if names_equal and domain and domain == candidate.website_domain:
            return not cities_known or cities_equal

        return False

    def _apply(self, business: Business, raw: RawBusiness) -> None:
        """Copy source values onto a record without inventing or erasing data."""
        if raw.name:
            business.name = raw.name.strip()
            business.name_normalized = normalize_name(raw.name) or normalize_text_fallback(
                raw.name
            )
        if raw.category:
            business.category = raw.category
        if raw.country:
            business.country = raw.country.upper()
        if raw.city:
            business.city = raw.city.strip()
        if raw.address:
            business.address = raw.address.strip()
            business.address_normalized = normalize_address(raw.address)
        if raw.phone:
            business.phone = raw.phone.strip()
        if raw.website:
            website = clean_website(raw.website)
            business.website = website
            business.website_domain = website_domain(website)
        if raw.email:
            business.email = raw.email
        if raw.instagram:
            business.instagram = raw.instagram
        if raw.facebook:
            business.facebook = raw.facebook
        if raw.latitude is not None:
            business.latitude = raw.latitude
        if raw.longitude is not None:
            business.longitude = raw.longitude
        business.last_updated_at = utcnow()


def normalize_text_fallback(value: str) -> str:
    """Last-resort normalized name so the column is never empty."""
    return " ".join(value.lower().split())


def record_activity(
    session: Session, business: Business, activity_type: str, description: str
) -> None:
    """Append a lead activity entry (used by manual lead management)."""
    from database.models import LeadActivity

    session.add(
        LeadActivity(
            business_id=business.id,
            activity_type=activity_type,
            description=description,
            created_at=utcnow(),
        )
    )


def count_businesses(session: Session, since: Optional[datetime] = None) -> int:
    from sqlalchemy import func

    stmt = select(func.count(Business.id))
    if since is not None:
        stmt = stmt.where(Business.discovered_at >= since)
    return int(session.scalar(stmt) or 0)
