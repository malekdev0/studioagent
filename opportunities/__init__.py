"""Opportunity detection and transparent lead scoring.

Rules read stored facts only (business fields and the newest website inspection);
scores are weighted sums with a written explanation. No AI service is involved.
"""

from opportunities.engine import (
    AnalysisRunResult,
    BusinessAnalysis,
    OpportunityEngine,
    analysis_stats,
    latest_score_for,
    opportunities_for,
)
from opportunities.rules import (
    CONFIDENCE_LABELS,
    OpportunityDraft,
    OpportunityRule,
    RULES,
    detect_opportunities,
    rule_label,
)
from opportunities.scoring import (
    PRIORITIES,
    PRIORITY_LABELS,
    ScoreResult,
    priority_for,
    score_business,
)

__all__ = [
    "AnalysisRunResult",
    "BusinessAnalysis",
    "CONFIDENCE_LABELS",
    "OpportunityDraft",
    "OpportunityEngine",
    "OpportunityRule",
    "PRIORITIES",
    "PRIORITY_LABELS",
    "RULES",
    "ScoreResult",
    "analysis_stats",
    "detect_opportunities",
    "latest_score_for",
    "opportunities_for",
    "priority_for",
    "rule_label",
    "score_business",
]
