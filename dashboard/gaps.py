"""Web-presence gaps: the businesses the Opportunities page is about.

A gap is one concrete, stored fact: no website at all, only a social or
directory profile, an unreachable site, or a site with no mobile indicators.
No gap is ever guessed; when the data needed to judge is missing, the business
simply has no gap of that kind.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import and_, or_

from database.models import Business, WebsiteInspection
from inspection.website_checker import INSPECTION_ERROR, INSPECTION_OK
from leads.normalize import website_domain
from opportunities.rules import SOCIAL_DOMAINS

GAP_ANY = "any"
GAP_NO_WEBSITE = "no_website"
GAP_SOCIAL = "social_only"
GAP_UNREACHABLE = "unreachable"
GAP_NOT_MOBILE = "not_mobile"

GAP_LABELS: dict[str, str] = {
    GAP_ANY: "Any web-presence gap",
    GAP_NO_WEBSITE: "No website",
    GAP_SOCIAL: "Social profile only",
    GAP_UNREACHABLE: "Website unreachable",
    GAP_NOT_MOBILE: "Not mobile-friendly",
}


def social_condition():
    """SQL condition: the listed URL is a social or directory profile.

    Patterns require a host boundary (`://` before the domain, or a dot before
    a subdomain) so `box.com` is not mistaken for `x.com`.
    """
    patterns = []
    for social in SOCIAL_DOMAINS:
        domain = social.rstrip(".")
        patterns.append(Business.website.ilike(f"%://{domain}%"))
        patterns.append(Business.website.ilike(f"%.{domain}%"))
    return or_(*patterns)


def gap_condition(gap: str):
    """SQL condition for one gap kind, for a query joining the latest inspection."""
    no_site = or_(Business.website.is_(None), Business.website == "")
    has_site = and_(Business.website.is_not(None), Business.website != "")
    social = and_(has_site, social_condition())
    unreachable = WebsiteInspection.status == INSPECTION_ERROR
    not_mobile = and_(
        WebsiteInspection.status == INSPECTION_OK,
        WebsiteInspection.mobile_indicators.is_(False),
    )

    if gap == GAP_NO_WEBSITE:
        return no_site
    if gap == GAP_SOCIAL:
        return social
    if gap == GAP_UNREACHABLE:
        return unreachable
    if gap == GAP_NOT_MOBILE:
        return not_mobile
    return or_(no_site, social, unreachable, not_mobile)


def is_social_website(url: Optional[str]) -> bool:
    domain = website_domain(url)
    if not domain:
        return False
    for social in SOCIAL_DOMAINS:
        cleaned = social.rstrip(".")
        if domain == cleaned or domain.endswith("." + cleaned) or cleaned in domain:
            return True
    return False


def gap_label(
    business: Business, inspection: Optional[WebsiteInspection]
) -> str:
    """The single strongest gap for one row, or an em dash when there is none."""
    if not (business.website or "").strip():
        return GAP_LABELS[GAP_NO_WEBSITE]
    if is_social_website(business.website):
        return GAP_LABELS[GAP_SOCIAL]
    if inspection is None:
        return "—"
    if inspection.status == INSPECTION_ERROR:
        return GAP_LABELS[GAP_UNREACHABLE]
    if inspection.status == INSPECTION_OK and inspection.mobile_indicators is False:
        return GAP_LABELS[GAP_NOT_MOBILE]
    return "—"
