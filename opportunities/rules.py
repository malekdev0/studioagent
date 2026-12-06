"""Opportunity rules.

Each rule turns stored facts (business fields plus the newest website
inspection) into one concrete, explainable opportunity. Rules never guess: if
the data needed to evaluate a rule is missing, the rule does not fire.

Weights feed the lead score. They express how much a missing capability matters
for a software studio's typical offer, not any measured conversion rate.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable, Optional

from config.categories import category_label
from database.models import Business, WebsiteInspection
from inspection.website_checker import (
    INSPECTION_BLOCKED,
    INSPECTION_ERROR,
    INSPECTION_OK,
)
from leads.normalize import website_domain

CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_UNCERTAIN = "uncertain"

CONFIDENCE_ORDER = {CONFIDENCE_HIGH: 0, CONFIDENCE_MEDIUM: 1, CONFIDENCE_UNCERTAIN: 2}
CONFIDENCE_LABELS = {
    CONFIDENCE_HIGH: "High",
    CONFIDENCE_MEDIUM: "Medium",
    CONFIDENCE_UNCERTAIN: "Uncertain",
}

# Categories where customers expect to book an appointment or a table online.
BOOKING_CATEGORIES = frozenset(
    {
        "restaurants",
        "cafes",
        "hotels",
        "guest_houses",
        "dentists",
        "doctors",
        "veterinary",
        "gyms",
        "hair_salons",
        "beauty_salons",
        "photographers",
        "childcare",
        "travel_agencies",
    }
)

# Categories where customers expect to order food online.
ORDERING_CATEGORIES = frozenset({"restaurants", "cafes", "bars", "bakeries"})

# Categories where customers expect to buy online.
RETAIL_CATEGORIES = frozenset(
    {
        "bakeries",
        "florists",
        "clothing_stores",
        "electronics_stores",
        "furniture_stores",
        "jewelry",
        "travel_agencies",
        "laundry",
    }
)

# Profiles that are not an owned website: they signal "no real site yet".
SOCIAL_DOMAINS = (
    "facebook.com",
    "fb.com",
    "instagram.com",
    "linktr.ee",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "business.site",
    "sites.google.com",
    "google.com/maps",
    "maps.app.goo.gl",
    "yelp.",
    "tripadvisor.",
    "booking.com",
    "airbnb.",
)


@dataclass(frozen=True)
class OpportunityDraft:
    """One detected opportunity, ready to persist."""

    category: str
    description: str
    evidence: str
    confidence: str
    weight: int = 0
    source_url: Optional[str] = None


Detector = Callable[[Business, Optional[WebsiteInspection]], Optional[OpportunityDraft]]


@dataclass(frozen=True)
class OpportunityRule:
    """A named rule with a weight and a detection function."""

    key: str
    label: str
    confidence: str
    weight: int
    detector: Detector
    categories: Optional[frozenset[str]] = None

    def applies_to(self, business: Business) -> bool:
        return self.categories is None or (business.category in self.categories)


def _inspection_error(inspection: Optional[WebsiteInspection]) -> str:
    if inspection is None or not inspection.inspection_details:
        return ""
    try:
        details = json.loads(inspection.inspection_details)
    except (TypeError, json.JSONDecodeError):
        return ""
    return str(details.get("error") or "")


def _draft(
    rule_key: str,
    description: str,
    evidence: str,
    source_url: Optional[str] = None,
) -> OpportunityDraft:
    rule = RULE_BY_KEY[rule_key]
    return OpportunityDraft(
        category=rule.key,
        description=description,
        evidence=evidence,
        confidence=rule.confidence,
        weight=rule.weight,
        source_url=source_url,
    )


# --------------------------------------------------------------------- detectors
def _missing_website(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    if (business.website or "").strip():
        return None
    return _draft(
        "missing_website",
        "No website at all: the business needs a first web presence.",
        f"The source ({business.source}) lists no website for this business.",
    )


def _social_only(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    domain = website_domain(business.website)
    if not domain:
        return None
    for social in SOCIAL_DOMAINS:
        if domain == social.rstrip(".") or domain.endswith("." + social.rstrip(".")) or social in domain:
            return _draft(
                "social_only_website",
                "Only a social or directory profile exists: the business needs an owned website.",
                f"The listed website is the profile {domain}, not a domain the business controls.",
                source_url=business.website,
            )
    return None


def _site_unreachable(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    if inspection is None or inspection.status != INSPECTION_ERROR:
        return None
    error = _inspection_error(inspection) or "The site did not respond"
    return _draft(
        "site_unreachable",
        "The listed website is unreachable: it may be broken, expired or misconfigured.",
        f"The last inspection could not read the site: {error}",
        source_url=business.website,
    )


def _no_https(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    if inspection is None or inspection.status != INSPECTION_OK:
        return None
    if inspection.https_enabled is not False:
        return None
    return _draft(
        "no_https",
        "The website has no HTTPS: visitors and search engines treat it as insecure.",
        "The checked pages were served over plain HTTP; no HTTPS version was used.",
        source_url=business.website,
    )


def _not_mobile_friendly(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    if inspection is None or inspection.status != INSPECTION_OK:
        return None
    if inspection.mobile_indicators is not False:
        return None
    return _draft(
        "not_mobile_friendly",
        "The website is not mobile-friendly: most local searches happen on a phone.",
        "No viewport meta tag and no responsive layout were found on the checked pages.",
        source_url=business.website,
    )


def _no_contact_page(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    if inspection is None or inspection.status != INSPECTION_OK:
        return None
    if inspection.contact_page_found is not False:
        return None
    return _draft(
        "no_contact_page",
        "No contact page was found: visitors have no clear way to get in touch.",
        "No same-site contact/kontakt/contacto link was found on the checked pages.",
        source_url=business.website,
    )


def _broken_links(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    if inspection is None or inspection.status != INSPECTION_OK:
        return None
    broken = inspection.broken_links or 0
    if broken < 2:
        return None
    return _draft(
        "broken_links",
        "The website has broken links: visitors hit dead ends and search ranking suffers.",
        f"{broken} internal link(s) returned an error during the last inspection.",
        source_url=business.website,
    )


def _no_booking(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    if inspection is None or inspection.status != INSPECTION_OK:
        return None
    if inspection.booking_found is not False:
        return None
    return _draft(
        "no_online_booking",
        "No online booking: customers must call during opening hours.",
        f"No booking phrase or booking service was found on the checked pages "
        f"({category_label(business.category)}).",
        source_url=business.website,
    )


def _no_ordering(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    if inspection is None or inspection.status != INSPECTION_OK:
        return None
    if inspection.ordering_found is not False:
        return None
    return _draft(
        "no_online_ordering",
        "No online ordering: orders depend on phone calls or walk-ins.",
        f"No ordering phrase or delivery platform was found on the checked pages "
        f"({category_label(business.category)}).",
        source_url=business.website,
    )


def _no_online_store(
    business: Business, inspection: Optional[WebsiteInspection]
) -> Optional[OpportunityDraft]:
    if inspection is None or inspection.status != INSPECTION_OK:
        return None
    if inspection.ecommerce_found is not False:
        return None
    return _draft(
        "no_online_store",
        "No online shop: products can only be bought in person.",
        f"No cart/checkout phrase or shop platform was found on the checked pages "
        f"({category_label(business.category)}).",
        source_url=business.website,
    )


# ------------------------------------------------------------------------ rules
RULES: tuple[OpportunityRule, ...] = (
    OpportunityRule("missing_website", "No website", CONFIDENCE_HIGH, 30, _missing_website),
    OpportunityRule("social_only_website", "Social profile only", CONFIDENCE_HIGH, 26, _social_only),
    OpportunityRule("site_unreachable", "Website unreachable", CONFIDENCE_MEDIUM, 24, _site_unreachable),
    OpportunityRule("not_mobile_friendly", "Not mobile-friendly", CONFIDENCE_MEDIUM, 18, _not_mobile_friendly),
    OpportunityRule("no_https", "No HTTPS", CONFIDENCE_HIGH, 14, _no_https),
    OpportunityRule(
        "no_online_booking",
        "No online booking",
        CONFIDENCE_MEDIUM,
        14,
        _no_booking,
        categories=BOOKING_CATEGORIES,
    ),
    OpportunityRule(
        "no_online_ordering",
        "No online ordering",
        CONFIDENCE_MEDIUM,
        14,
        _no_ordering,
        categories=ORDERING_CATEGORIES,
    ),
    OpportunityRule(
        "no_online_store",
        "No online shop",
        CONFIDENCE_MEDIUM,
        12,
        _no_online_store,
        categories=RETAIL_CATEGORIES,
    ),
    OpportunityRule("broken_links", "Broken links", CONFIDENCE_MEDIUM, 10, _broken_links),
    OpportunityRule("no_contact_page", "No contact page", CONFIDENCE_MEDIUM, 8, _no_contact_page),
)

RULE_BY_KEY: dict[str, OpportunityRule] = {rule.key: rule for rule in RULES}
RULE_KEYS: frozenset[str] = frozenset(RULE_BY_KEY)


def rule_label(key: str) -> str:
    rule = RULE_BY_KEY.get(key)
    return rule.label if rule else key.replace("_", " ").title()


def detect_opportunities(
    business: Business,
    inspection: Optional[WebsiteInspection] = None,
) -> list[OpportunityDraft]:
    """Every rule that fires for this business, strongest first."""
    drafts: list[OpportunityDraft] = []
    for rule in RULES:
        if not rule.applies_to(business):
            continue
        try:
            draft = rule.detector(business, inspection)
        except Exception:  # noqa: BLE001 - a bad row must not stop the analysis
            draft = None
        if draft is not None:
            drafts.append(draft)
    drafts.sort(key=lambda item: item.weight, reverse=True)
    return drafts


def is_blocked_inspection(inspection: Optional[WebsiteInspection]) -> bool:
    """True when robots.txt prevented us from judging the site (we stay silent)."""
    return inspection is not None and inspection.status == INSPECTION_BLOCKED


__all__ = [
    "BOOKING_CATEGORIES",
    "CONFIDENCE_HIGH",
    "CONFIDENCE_LABELS",
    "CONFIDENCE_MEDIUM",
    "CONFIDENCE_ORDER",
    "CONFIDENCE_UNCERTAIN",
    "ORDERING_CATEGORIES",
    "OpportunityDraft",
    "OpportunityRule",
    "RETAIL_CATEGORIES",
    "RULES",
    "RULE_BY_KEY",
    "RULE_KEYS",
    "detect_opportunities",
    "is_blocked_inspection",
    "rule_label",
]
