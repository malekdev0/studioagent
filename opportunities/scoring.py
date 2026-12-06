"""Transparent lead scoring.

The score is a weighted sum of detected opportunities, contactability and
recency, adjusted for the lead's manual status. Every point is written into the
explanation, so a score can always be checked against the rules that produced
it. There is no model, no training data and no hidden weighting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from config.categories import category_label
from database.models import Business, utcnow
from opportunities.rules import OpportunityDraft, rule_label

HOT = "hot"
WARM = "warm"
COLD = "cold"
LOW = "low"

PRIORITIES: tuple[str, ...] = (HOT, WARM, COLD, LOW)
PRIORITY_LABELS = {HOT: "Hot", WARM: "Warm", COLD: "Cold", LOW: "Low"}
PRIORITY_ORDER = {HOT: 0, WARM: 1, COLD: 2, LOW: 3}

MAX_OPPORTUNITY_POINTS = 70
MAX_CONTACTABILITY_POINTS = 20

CONTACT_POINTS = {"phone": 8, "website": 6, "address": 4, "city": 3}
RECENCY_POINTS = (30, 5), (90, 2)

STATUS_ADJUSTMENTS: dict[str, int] = {
    "new": 0,
    "interested": 0,
    "contacted": -8,
    "replied": -4,
    "client": -45,
    "not_interested": -35,
    "archived": -45,
}


@dataclass
class ScoreResult:
    """A computed score with its full justification."""

    score: int
    priority: str
    explanation: str
    opportunity_points: int = 0
    contactability_points: int = 0
    recency_points: int = 0
    status_adjustment: int = 0
    contributions: list[str] = field(default_factory=list)


def priority_for(score: int, hot: int = 65, warm: int = 45, cold: int = 25) -> str:
    if score >= hot:
        return HOT
    if score >= warm:
        return WARM
    if score >= cold:
        return COLD
    return LOW


def score_business(
    business: Business,
    opportunities: list[OpportunityDraft],
    now: Optional[datetime] = None,
    *,
    hot_threshold: int = 65,
    warm_threshold: int = 45,
    cold_threshold: int = 25,
) -> ScoreResult:
    """Compute a 0–100 score and an explanation naming every component."""
    now = now or utcnow()
    contributions: list[str] = []

    raw_opportunity = sum(item.weight for item in opportunities)
    opportunity_points = min(MAX_OPPORTUNITY_POINTS, raw_opportunity)
    if opportunities:
        detail = ", ".join(
            f"{rule_label(item.category)} (+{item.weight})" for item in opportunities
        )
        if raw_opportunity > MAX_OPPORTUNITY_POINTS:
            detail += f" — capped at {MAX_OPPORTUNITY_POINTS}"
        contributions.append(f"Opportunities: {detail}")
        contributions.append(f"Opportunity points: {opportunity_points}")

    contactability_points = 0
    contact_reasons: list[str] = []
    for field_name, points in CONTACT_POINTS.items():
        value = getattr(business, field_name, None)
        if value:
            contactability_points += points
            contact_reasons.append(field_name)
    contactability_points = min(MAX_CONTACTABILITY_POINTS, contactability_points)
    if contact_reasons:
        contributions.append(
            f"Reachable via {', '.join(contact_reasons)} (+{contactability_points})"
        )
    else:
        contributions.append("No phone, website, address or city stored (+0)")

    recency_points = 0
    if business.discovered_at is not None:
        age_days = max(0, (now - business.discovered_at).days)
        for days, points in RECENCY_POINTS:
            if age_days <= days:
                recency_points = points
                break
        contributions.append(f"Discovered {age_days} day(s) ago (+{recency_points})")

    status_adjustment = STATUS_ADJUSTMENTS.get(business.status, 0)
    if status_adjustment:
        contributions.append(
            f"Lead status '{business.status}' ({status_adjustment:+d})"
        )

    raw_score = (
        opportunity_points + contactability_points + recency_points + status_adjustment
    )
    score = max(0, min(100, raw_score))
    priority = priority_for(score, hot_threshold, warm_threshold, cold_threshold)

    headline = (
        f"Score {score}/100 · {PRIORITY_LABELS[priority]} priority · "
        f"{category_label(business.category)}"
    )
    explanation = headline + "\n" + "\n".join(f"· {line}" for line in contributions)
    return ScoreResult(
        score=score,
        priority=priority,
        explanation=explanation,
        opportunity_points=opportunity_points,
        contactability_points=contactability_points,
        recency_points=recency_points,
        status_adjustment=status_adjustment,
        contributions=contributions,
    )


def score_explanation_lines(explanation: Optional[str]) -> list[str]:
    """Split a stored explanation into display lines."""
    if not explanation:
        return []
    return [line.lstrip("· ").strip() for line in explanation.splitlines() if line.strip()]


__all__ = [
    "COLD",
    "HOT",
    "LOW",
    "MAX_CONTACTABILITY_POINTS",
    "MAX_OPPORTUNITY_POINTS",
    "PRIORITIES",
    "PRIORITY_LABELS",
    "PRIORITY_ORDER",
    "ScoreResult",
    "WARM",
    "priority_for",
    "score_business",
    "score_explanation_lines",
]
