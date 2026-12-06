"""Batch opportunity analysis and lead scoring.

Analysis is local and deterministic: it reads the stored business and its newest
website inspection, applies the rules and writes the opportunities plus a new
score. Nothing here uses the network or an AI service.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional, Sequence

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from config.settings import ScoringSettings
from database.models import Business, LeadScore, Opportunity, WebsiteInspection, utcnow
from inspection.service import latest_inspection_for
from opportunities.rules import (
    RULES,
    RULE_BY_KEY,
    OpportunityDraft,
    detect_opportunities,
    rule_label,
)
from opportunities.scoring import ScoreResult, score_business

logger = logging.getLogger(__name__)

RULE_SORT_ORDER = {rule.key: index for index, rule in enumerate(RULES)}


@dataclass
class BusinessAnalysis:
    """What the engine found for one business."""

    business_id: int
    opportunities: list[OpportunityDraft]
    score: int
    priority: str
    explanation: str
    score_changed: bool = False


@dataclass
class AnalysisRunResult:
    """Summary of one analysis batch (shown in the dashboard)."""

    started_at: datetime
    finished_at: Optional[datetime] = None
    leads_selected: int = 0
    leads_analyzed: int = 0
    opportunities_found: int = 0
    hot_leads: int = 0
    warm_leads: int = 0
    scores_changed: int = 0
    failures: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"{self.leads_analyzed} lead(s) analysed, "
            f"{self.opportunities_found} opportunity(ies), "
            f"{self.hot_leads} hot and {self.warm_leads} warm lead(s)"
        )


class OpportunityEngine:
    """Detects opportunities and scores leads in bounded batches."""

    def __init__(self, settings: ScoringSettings) -> None:
        self.settings = settings

    # ------------------------------------------------------------- selection
    def select_targets(
        self,
        session: Session,
        limit: Optional[int] = None,
        force: bool = False,
        exclude_categories: Sequence[str] = (),
    ) -> list[Business]:
        """Leads never analysed, or whose data changed since the last score."""
        limit = limit or self.settings.max_leads_per_run
        latest = latest_score_ranked_subquery()
        latest_inspection = (
            select(
                WebsiteInspection.business_id.label("business_id"),
                func.max(WebsiteInspection.inspected_at).label("last_inspected"),
            )
            .group_by(WebsiteInspection.business_id)
            .subquery()
        )

        query = (
            select(Business)
            .outerjoin(latest, latest.c.business_id == Business.id)
            .outerjoin(
                latest_inspection,
                latest_inspection.c.business_id == Business.id,
            )
        )
        if exclude_categories:
            query = query.where(Business.category.notin_(list(exclude_categories)))
        if not force:
            query = query.where(
                or_(
                    latest.c.calculated_at.is_(None),
                    latest.c.calculated_at < Business.last_updated_at,
                    latest_inspection.c.last_inspected > latest.c.calculated_at,
                )
            )

        never_scored_first = case((latest.c.calculated_at.is_(None), 0), else_=1)
        query = query.order_by(
            never_scored_first,
            latest.c.calculated_at.asc().nulls_first(),
            Business.id.asc(),
        ).limit(limit)
        return list(session.scalars(query).all())

    # ------------------------------------------------------------- analysis
    def analyze_business(
        self, session: Session, business: Business, now: Optional[datetime] = None
    ) -> BusinessAnalysis:
        now = now or utcnow()
        inspection = latest_inspection_for(session, business.id)
        drafts = detect_opportunities(business, inspection)
        self._sync_opportunities(session, business, drafts, now)

        result: ScoreResult = score_business(
            business,
            drafts,
            now,
            hot_threshold=self.settings.hot_threshold,
            warm_threshold=self.settings.warm_threshold,
            cold_threshold=self.settings.cold_threshold,
        )
        changed = self._save_score(session, business, result, now)
        return BusinessAnalysis(
            business_id=business.id,
            opportunities=drafts,
            score=result.score,
            priority=result.priority,
            explanation=result.explanation,
            score_changed=changed,
        )

    def run(
        self,
        session: Session,
        limit: Optional[int] = None,
        force: bool = False,
        now: Optional[datetime] = None,
        exclude_categories: Sequence[str] = (),
        on_progress: Optional[Callable[..., None]] = None,
    ) -> AnalysisRunResult:
        now = now or utcnow()
        result = AnalysisRunResult(started_at=now)
        targets = self.select_targets(
            session,
            limit=limit,
            force=force,
            exclude_categories=exclude_categories,
        )
        result.leads_selected = len(targets)

        def report(done: int, total: int, note: str = "") -> None:
            if on_progress is None:
                return
            try:
                on_progress(done, total, note)
            except Exception:  # noqa: BLE001 - reporting never breaks scoring
                logger.debug("Scoring progress reporting failed", exc_info=True)

        report(0, len(targets), f"Scoring {len(targets)} lead(s)")
        processed = 0
        for business in targets:
            processed += 1
            try:
                analysis = self.analyze_business(session, business, now)
            except Exception as exc:  # noqa: BLE001 - one lead must not stop the batch
                logger.exception("Opportunity analysis failed for business %s", business.id)
                result.failures.append(f"{business.name}: {exc}")
                report(processed, len(targets), f"Scored {processed} of {len(targets)} lead(s)")
                continue

            result.leads_analyzed += 1
            result.opportunities_found += len(analysis.opportunities)
            if analysis.score_changed:
                result.scores_changed += 1
            if analysis.priority == "hot":
                result.hot_leads += 1
            elif analysis.priority == "warm":
                result.warm_leads += 1
            report(
                processed,
                len(targets),
                f"Scored {processed} of {len(targets)} lead(s)",
            )

        session.commit()
        result.finished_at = utcnow()
        logger.info("Opportunity analysis finished: %s", result.summary())
        return result

    # --------------------------------------------------------------- writing
    def _sync_opportunities(
        self,
        session: Session,
        business: Business,
        drafts: list[OpportunityDraft],
        now: datetime,
    ) -> None:
        """Replace this business's rule-based opportunities with the current set.

        Opportunities whose category is not one of our rules (for example a note
        added by a future phase) are left untouched.
        """
        existing = session.scalars(
            select(Opportunity).where(Opportunity.business_id == business.id)
        ).all()
        managed = {row.category: row for row in existing if row.category in RULE_BY_KEY}
        current: set[str] = set()

        for draft in drafts:
            row = managed.get(draft.category)
            if row is None:
                session.add(
                    Opportunity(
                        business_id=business.id,
                        category=draft.category,
                        description=draft.description,
                        evidence=draft.evidence,
                        source_url=draft.source_url,
                        confidence=draft.confidence,
                        detected_at=now,
                    )
                )
            else:
                row.description = draft.description
                row.evidence = draft.evidence
                row.source_url = draft.source_url
                row.confidence = draft.confidence
                row.detected_at = now
            current.add(draft.category)

        for category, row in managed.items():
            if category not in current:
                session.delete(row)

    def _save_score(
        self,
        session: Session,
        business: Business,
        result: ScoreResult,
        now: datetime,
    ) -> bool:
        """Keep score history, but do not store identical scores again."""
        latest = latest_score_for(session, business.id)
        if (
            latest is not None
            and latest.score == result.score
            and latest.priority == result.priority
            and latest.explanation == result.explanation
        ):
            latest.calculated_at = now
            return False

        session.add(
            LeadScore(
                business_id=business.id,
                score=result.score,
                priority=result.priority,
                explanation=result.explanation,
                calculated_at=now,
            )
        )
        return True


# --------------------------------------------------------------------- queries
def latest_score_ranked_subquery():
    """One row per business: its newest lead score."""
    ranked = (
        select(
            LeadScore.business_id.label("business_id"),
            LeadScore.id.label("score_id"),
            LeadScore.score.label("score"),
            LeadScore.priority.label("priority"),
            LeadScore.explanation.label("explanation"),
            LeadScore.calculated_at.label("calculated_at"),
            func.row_number()
            .over(
                partition_by=LeadScore.business_id,
                order_by=(LeadScore.calculated_at.desc(), LeadScore.id.desc()),
            )
            .label("row_number"),
        )
        .subquery()
    )
    return select(
        ranked.c.business_id,
        ranked.c.score_id,
        ranked.c.score,
        ranked.c.priority,
        ranked.c.explanation,
        ranked.c.calculated_at,
    ).where(ranked.c.row_number == 1).subquery()


def latest_score_for(session: Session, business_id: int) -> Optional[LeadScore]:
    return session.scalar(
        select(LeadScore)
        .where(LeadScore.business_id == business_id)
        .order_by(LeadScore.calculated_at.desc(), LeadScore.id.desc())
        .limit(1)
    )


def opportunities_for(session: Session, business_id: int) -> list[Opportunity]:
    rows = session.scalars(
        select(Opportunity).where(Opportunity.business_id == business_id)
    ).all()
    return sorted(rows, key=lambda row: RULE_SORT_ORDER.get(row.category, 99))


def analysis_stats(session: Session, excluded_categories: Sequence[str] = ()) -> dict[str, int]:
    """Counts shown on the Opportunities page, all from stored rows.

    Businesses in a category the user filtered out are left out of every count.
    """
    latest = latest_score_ranked_subquery()
    excluded = list(excluded_categories)
    condition = [Business.category.notin_(excluded)] if excluded else []

    total_businesses = int(
        session.scalar(select(func.count(Business.id)).where(*condition)) or 0
    )
    scores = session.execute(
        select(latest.c.priority, func.count(latest.c.business_id))
        .join(Business, Business.id == latest.c.business_id)
        .where(*condition)
        .group_by(latest.c.priority)
    ).all()
    by_priority = {priority: int(count) for priority, count in scores}
    average = (
        session.scalar(
            select(func.avg(latest.c.score))
            .join(Business, Business.id == latest.c.business_id)
            .where(*condition)
        )
        or 0
    )
    opportunities = int(
        session.scalar(
            select(func.count(Opportunity.id))
            .join(Business, Business.id == Opportunity.business_id)
            .where(*condition)
        )
        or 0
    )
    with_opportunities = int(
        session.scalar(
            select(func.count(func.distinct(Opportunity.business_id)))
            .join(Business, Business.id == Opportunity.business_id)
            .where(*condition)
        )
        or 0
    )
    return {
        "total_businesses": total_businesses,
        "analysed": sum(by_priority.values()),
        "hot": by_priority.get("hot", 0),
        "warm": by_priority.get("warm", 0),
        "cold": by_priority.get("cold", 0),
        "low": by_priority.get("low", 0),
        "opportunities": opportunities,
        "leads_with_opportunities": with_opportunities,
        "average_score": int(round(float(average))),
    }


def opportunity_counts_by_rule(session: Session) -> list[tuple[str, int]]:
    """Number of businesses carrying each opportunity, strongest rule first."""
    rows = session.execute(
        select(Opportunity.category, func.count(Opportunity.id)).group_by(
            Opportunity.category
        )
    ).all()
    counts = {category: int(count) for category, count in rows}
    ordered = [
        (rule.key, counts[rule.key])
        for rule in RULES
        if counts.get(rule.key)
    ]
    unknown = sorted(
        (key, count) for key, count in counts.items() if key not in RULE_BY_KEY
    )
    return ordered + unknown


def count_opportunities_for(session: Session, business_ids: list[int]) -> dict[int, int]:
    if not business_ids:
        return {}
    rows = session.execute(
        select(Opportunity.business_id, func.count(Opportunity.id))
        .where(Opportunity.business_id.in_(business_ids))
        .group_by(Opportunity.business_id)
    ).all()
    return {int(business_id): int(count) for business_id, count in rows}


def top_opportunity_labels(session: Session, business_ids: list[int]) -> dict[int, str]:
    """One short label per business: its highest-weighted opportunity."""
    if not business_ids:
        return {}
    rows = session.scalars(
        select(Opportunity).where(Opportunity.business_id.in_(business_ids))
    ).all()
    best: dict[int, Opportunity] = {}
    for row in rows:
        current = best.get(row.business_id)
        if current is None or RULE_SORT_ORDER.get(row.category, 99) < RULE_SORT_ORDER.get(
            current.category, 99
        ):
            best[row.business_id] = row
    return {
        business_id: rule_label(row.category)
        for business_id, row in best.items()
    }


__all__ = [
    "AnalysisRunResult",
    "BusinessAnalysis",
    "OpportunityEngine",
    "analysis_stats",
    "count_opportunities_for",
    "latest_score_for",
    "latest_score_ranked_subquery",
    "opportunities_for",
    "opportunity_counts_by_rule",
    "top_opportunity_labels",
]
