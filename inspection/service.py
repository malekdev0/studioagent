"""Batch website inspection: selection, execution and persistence.

Only the network work runs in threads. Database writes happen serially on the
caller's session, matching the discovery engine's pattern so SQLite never sees
concurrent writers.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional, Sequence

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from config.settings import InspectionSettings
from database.models import Business, WebsiteInspection, utcnow
from inspection.website_checker import (
    INSPECTION_BLOCKED,
    INSPECTION_ERROR,
    INSPECTION_INVALID,
    INSPECTION_OK,
    WebsiteChecker,
)

logger = logging.getLogger(__name__)


@dataclass
class InspectionRunResult:
    """Summary of one inspection batch (shown in the dashboard)."""

    started_at: datetime
    finished_at: Optional[datetime] = None
    sites_selected: int = 0
    sites_inspected: int = 0
    sites_ok: int = 0
    sites_failed: int = 0
    sites_blocked: int = 0
    broken_links_found: int = 0
    failures: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [
            f"{self.sites_inspected} website(s) inspected",
            f"{self.sites_ok} ok",
            f"{self.sites_failed} failed",
            f"{self.sites_blocked} blocked by robots.txt",
        ]
        if self.broken_links_found:
            parts.append(f"{self.broken_links_found} broken link(s)")
        return ", ".join(parts)


class WebsiteInspectionService:
    """Selects businesses that need inspection and stores the findings."""

    def __init__(self, checker: WebsiteChecker, settings: InspectionSettings) -> None:
        self.checker = checker
        self.settings = settings

    def close(self) -> None:
        self.checker.close()

    def __enter__(self) -> "WebsiteInspectionService":
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------- selection
    def select_targets(
        self,
        session: Session,
        limit: Optional[int] = None,
        force: bool = False,
        now: Optional[datetime] = None,
        exclude_categories: Sequence[str] = (),
    ) -> list[Business]:
        """Businesses with a website that is due for (re)inspection."""
        now = now or utcnow()
        limit = limit or self.settings.max_sites_per_run

        latest = latest_inspection_ranked_subquery()
        query = (
            select(Business)
            .outerjoin(latest, latest.c.business_id == Business.id)
            .where(Business.website.is_not(None), Business.website != "")
        )
        if exclude_categories:
            query = query.where(Business.category.notin_(list(exclude_categories)))

        if not force:
            okay_cutoff = now - timedelta(days=self.settings.revisit_after_days)
            retry_cutoff = now - timedelta(hours=self.settings.retry_after_hours)
            is_fresh = case(
                (latest.c.status == INSPECTION_OK, latest.c.inspected_at >= okay_cutoff),
                else_=latest.c.inspected_at >= retry_cutoff,
            )
            query = query.where(
                or_(latest.c.business_id.is_(None), is_fresh.is_(False))
            )

        never_inspected_first = case((latest.c.business_id.is_(None), 0), else_=1)
        query = query.order_by(
            never_inspected_first,
            latest.c.inspected_at.asc().nulls_first(),
            Business.id.asc(),
        ).limit(limit)
        return list(session.scalars(query).all())

    # ------------------------------------------------------------------ run
    def run(
        self,
        session: Session,
        limit: Optional[int] = None,
        force: bool = False,
        now: Optional[datetime] = None,
        exclude_categories: Sequence[str] = (),
        on_progress: Optional[Callable[..., None]] = None,
    ) -> InspectionRunResult:
        now = now or utcnow()
        result = InspectionRunResult(started_at=now)

        def report(done: int, total: int, note: str = "") -> None:
            if on_progress is None:
                return
            try:
                on_progress(done, total, note)
            except Exception:  # noqa: BLE001 - reporting never breaks the batch
                logger.debug("Inspection progress reporting failed", exc_info=True)

        targets = self.select_targets(
            session,
            limit=limit,
            force=force,
            now=now,
            exclude_categories=exclude_categories,
        )
        result.sites_selected = len(targets)
        report(0, len(targets), f"Fetching {len(targets)} website(s)")
        if not targets:
            result.finished_at = utcnow()
            return result

        # Close the read transaction before the network work: a hosted database
        # stops a connection that stays idle inside a transaction while websites
        # answer slowly, and the whole batch would be lost at the first write.
        session.commit()

        outcomes: dict[int, object] = {}
        fetched = 0
        max_workers = max(1, min(self.settings.concurrency, len(targets)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(self.checker.inspect, business.website or ""): business
                for business in targets
            }
            for future in as_completed(futures):
                business = futures[future]
                try:
                    outcomes[business.id] = future.result()
                except Exception as exc:  # noqa: BLE001 - isolate one bad site
                    outcomes[business.id] = exc
                fetched += 1
                report(
                    fetched,
                    len(targets),
                    f"Checked {fetched} of {len(targets)} website(s)",
                )

        stored = 0
        for business in targets:
            stored += 1
            outcome = outcomes.get(business.id)
            if isinstance(outcome, BaseException):
                logger.error("Website inspection failed for %s: %s", business.website, outcome)
                result.failures.append(f"{business.name}: {outcome}")
                result.sites_failed += 1
                continue

            inspection = WebsiteInspection(
                business_id=business.id,
                status=outcome.status,
                https_enabled=outcome.https_enabled,
                mobile_indicators=outcome.mobile_indicators,
                contact_page_found=outcome.contact_page_found,
                booking_found=outcome.booking_found,
                ordering_found=outcome.ordering_found,
                ecommerce_found=outcome.ecommerce_found,
                broken_links=outcome.broken_links,
                inspection_details=outcome.details_json(),
                inspected_at=now,
            )
            session.add(inspection)
            self._store_contacts(business, outcome)

            result.sites_inspected += 1
            if outcome.status == INSPECTION_OK:
                result.sites_ok += 1
                result.broken_links_found += int(outcome.broken_links or 0)
            elif outcome.status == INSPECTION_BLOCKED:
                result.sites_blocked += 1
            else:
                result.sites_failed += 1
                result.failures.append(
                    f"{business.name} ({business.website}): "
                    f"{outcome.details.get('error', outcome.status)}"
                )
            report(
                stored,
                len(targets),
                f"Stored {stored} of {len(targets)} inspection(s)",
            )

        session.commit()
        result.finished_at = utcnow()
        logger.info("Website inspection finished: %s", result.summary())
        return result

    @staticmethod
    def _store_contacts(business: Business, outcome) -> None:
        """Store contact details the site published; keep what is known."""
        if not business.email and outcome.email:
            business.email = outcome.email
        if not business.instagram and outcome.instagram:
            business.instagram = outcome.instagram
        if not business.facebook and outcome.facebook:
            business.facebook = outcome.facebook


# --------------------------------------------------------------------- queries
def latest_inspection_ranked_subquery():
    """One row per business: its newest inspection (status, time, id)."""
    ranked = (
        select(
            WebsiteInspection.business_id.label("business_id"),
            WebsiteInspection.id.label("inspection_id"),
            WebsiteInspection.status.label("status"),
            WebsiteInspection.inspected_at.label("inspected_at"),
            func.row_number()
            .over(
                partition_by=WebsiteInspection.business_id,
                order_by=(
                    WebsiteInspection.inspected_at.desc(),
                    WebsiteInspection.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .subquery()
    )
    return select(
        ranked.c.business_id,
        ranked.c.inspection_id,
        ranked.c.status,
        ranked.c.inspected_at,
    ).where(ranked.c.row_number == 1).subquery()


def latest_inspection_for(session: Session, business_id: int) -> Optional[WebsiteInspection]:
    """Newest stored inspection for one business, or None."""
    return session.scalar(
        select(WebsiteInspection)
        .where(WebsiteInspection.business_id == business_id)
        .order_by(WebsiteInspection.inspected_at.desc(), WebsiteInspection.id.desc())
        .limit(1)
    )


def inspection_stats(session: Session, excluded_categories: Sequence[str] = ()) -> dict[str, int]:
    """Counts used by the dashboard (all derived from stored rows)."""
    latest = latest_inspection_ranked_subquery()
    excluded = list(excluded_categories)

    website_query = select(func.count(Business.id)).where(
        and_(Business.website.is_not(None), Business.website != "")
    )
    latest_query = (
        select(
            latest.c.status,
            func.count(latest.c.business_id),
        )
        .join(Business, Business.id == latest.c.business_id)
        .group_by(latest.c.status)
    )
    if excluded:
        website_query = website_query.where(Business.category.notin_(excluded))
        latest_query = latest_query.where(Business.category.notin_(excluded))

    with_website = int(session.scalar(website_query) or 0)
    latest_rows = session.execute(latest_query).all()
    by_status = {status: int(count) for status, count in latest_rows}

    inspected = sum(by_status.values())
    return {
        "with_website": with_website,
        "inspected": inspected,
        "never_inspected": max(0, with_website - inspected),
        "ok": by_status.get(INSPECTION_OK, 0),
        "failed": by_status.get(INSPECTION_ERROR, 0)
        + by_status.get(INSPECTION_INVALID, 0),
        "blocked": by_status.get(INSPECTION_BLOCKED, 0),
    }
