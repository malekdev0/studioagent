"""Discovery engine: plans work, fetches in parallel, persists safely."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from sqlalchemy.orm import Session

from config.settings import DiscoverySettings
from database.models import utcnow
from discovery.queue import claim_due_jobs, ensure_plan, mark_failure, mark_success
from discovery.queue import recover_interrupted_jobs, revive_exhausted_jobs
from discovery.sources.base import DiscoverySource, JobSpec
from discovery.sources.openstreetmap import OpenStreetMapSource
from leads.manager import (
    OUTCOME_CREATED,
    OUTCOME_DUPLICATE,
    OUTCOME_UPDATED,
    LeadManager,
)

logger = logging.getLogger(__name__)


def _monotonic() -> float:
    """Monotonic clock for the search budget (patched in tests)."""
    return time.monotonic()


@dataclass
class CycleResult:
    """Summary of one discovery cycle (used by the dashboard)."""

    started_at: datetime
    finished_at: Optional[datetime] = None
    jobs_planned: int = 0
    jobs_run: int = 0
    businesses_created: int = 0
    businesses_updated: int = 0
    duplicates_skipped: int = 0
    records_rejected: int = 0
    recovered_jobs: int = 0
    revived_jobs: int = 0
    stopped_early: bool = False
    failures: list[str] = field(default_factory=list)

    def summary(self) -> str:
        text = (
            f"{self.jobs_run} job(s) run, {self.businesses_created} new business(es), "
            f"{self.businesses_updated} updated, {self.duplicates_skipped} duplicate(s) skipped"
        )
        if self.stopped_early:
            text += " (stopped as soon as the target was reached)"
        if self.failures:
            # The first real error is the useful part: it names the host and the
            # reason, so a zero-result loop explains itself in the dashboard.
            text += f", {len(self.failures)} failure(s) — {self.failures[0][:200]}"
        return text


class DiscoveryEngine:
    """Runs discovery jobs against a source and stores the results."""

    def __init__(self, source: DiscoverySource, settings: DiscoverySettings) -> None:
        self.source = source
        self.settings = settings

    def run_cycle(
        self,
        session: Session,
        now: Optional[datetime] = None,
        on_progress: Optional[Callable[..., None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
        contactable_only: bool = False,
    ) -> CycleResult:
        now = now or utcnow()
        result = CycleResult(started_at=now)
        # A filtered search skips the businesses without an email, so the area
        # is revisited soon to collect them for the normal lists.
        stored_settings = self.settings
        if contactable_only:
            stored_settings = self.settings.model_copy(
                update={
                    "revisit_interval_hours": min(
                        24, self.settings.revisit_interval_hours
                    )
                }
            )

        def report(done: int, total: int, note: str = "") -> None:
            if on_progress is None:
                return
            try:
                on_progress(done, total, note)
            except Exception:  # noqa: BLE001 - reporting never breaks discovery
                logger.debug("Discovery progress reporting failed", exc_info=True)

        # 1. Recover jobs interrupted by a crash/restart before doing anything.
        result.recovered_jobs = recover_interrupted_jobs(session, now)

        # 2. Requeue jobs that ran out of attempts. Without this a temporary
        #    Overpass outage blacklists them forever and the queue never
        #    produces another business.
        try:
            result.revived_jobs = revive_exhausted_jobs(
                session,
                limit=max(10, self.settings.max_jobs_per_cycle * 4),
                now=now,
            )
        except Exception:  # noqa: BLE001 - reviving must never stop discovery
            logger.exception("Reviving exhausted discovery jobs failed")

        # 3. Expand the plan gradually (never the whole world at once).
        if self.settings.auto_build_plan:
            try:
                result.jobs_planned = ensure_plan(session, self.source, self.settings, now)
            except Exception as exc:  # noqa: BLE001 - one bad plan must not stop discovery
                logger.exception("Planning discovery jobs failed")
                result.failures.append(f"planning: {exc}")

        # 4. Search for the whole chosen window. Batches are claimed back to
        #    back until the budget is spent or nothing is due, so a short window
        #    finds businesses instead of waiting for the next scheduler run.
        budget_seconds = max(1, int(self.settings.search_minutes)) * 60
        started = _monotonic()
        deadline = started + budget_seconds

        def elapsed() -> int:
            return min(budget_seconds, int(_monotonic() - started))

        report(0, budget_seconds, f"Planning a {self.settings.search_minutes} minute search")

        manager = LeadManager(session)
        batches = 0
        while _monotonic() < deadline:
            specs = claim_due_jobs(
                session,
                self.settings.max_jobs_per_cycle,
                now,
                exclude_categories=self.settings.excluded_categories,
            )
            if not specs:
                report(elapsed(), budget_seconds, "No searches due right now")
                break
            # End the claim transaction before the network work starts: a
            # hosted database drops a connection that sits idle inside a
            # transaction while a slow server answers.
            session.commit()
            batches += 1
            report(
                elapsed(),
                budget_seconds,
                f"{result.jobs_run} search(es) done · "
                f"{result.businesses_created} new business(es)",
            )

            # 5. Fetch concurrently. Only the network work runs in threads; all
            #    database writes happen on this thread with a single session.
            fetched: dict[int, object] = {}
            fetch_done = 0
            with ThreadPoolExecutor(
                max_workers=min(self.settings.concurrency, len(specs))
            ) as pool:
                futures = {
                    pool.submit(self._fetch, spec, contactable_only): spec
                    for spec in specs
                }
                for future in as_completed(futures):
                    spec = futures[future]
                    try:
                        fetched[spec.id] = future.result()
                    except Exception as exc:  # noqa: BLE001 - report per job
                        fetched[spec.id] = exc
                    fetch_done += 1
                    report(
                        elapsed(),
                        budget_seconds,
                        f"Fetched {fetch_done}/{len(specs)} search(es) · "
                        f"{result.businesses_created} new business(es)",
                    )

            for spec in specs:
                outcome = fetched.get(spec.id)
                if isinstance(outcome, BaseException):
                    logger.error(
                        "Discovery job %s (%s/%s) failed: %s",
                        spec.id,
                        spec.region_key,
                        spec.category,
                        outcome,
                    )
                    result.failures.append(f"{spec.region_key}/{spec.category}: {outcome}")
                    mark_failure(session, spec.id, str(outcome), self.settings)
                    continue

                created = updated = duplicates = rejected = 0
                for raw in outcome.businesses:  # type: ignore[attr-defined]
                    try:
                        upsert = manager.upsert(raw)
                    except Exception:  # noqa: BLE001 - one malformed record only
                        rejected += 1
                        logger.warning(
                            "Rejected a malformed record from %s/%s",
                            spec.region_key,
                            spec.category,
                            exc_info=True,
                        )
                        continue
                    if upsert.outcome == OUTCOME_CREATED:
                        created += 1
                    elif upsert.outcome == OUTCOME_UPDATED:
                        updated += 1
                    elif upsert.outcome == OUTCOME_DUPLICATE:
                        duplicates += 1

                session.commit()
                mark_success(
                    session,
                    spec.id,
                    businesses_found=created + updated + duplicates,
                    settings=stored_settings,
                )

                result.jobs_run += 1
                result.businesses_created += created
                result.businesses_updated += updated
                result.duplicates_skipped += duplicates
                result.records_rejected += rejected
                report(
                    elapsed(),
                    budget_seconds,
                    f"Stored {spec.region_key} · {spec.category} "
                    f"({created + updated + duplicates} business(es)) · "
                    f"{result.businesses_created} new this loop",
                )

            # A target loop can stop as soon as it has enough leads, instead
            # of spending the rest of the search window on extra requests.
            if should_stop is not None:
                try:
                    if should_stop():
                        result.stopped_early = True
                        report(
                            elapsed(),
                            budget_seconds,
                            "Stopped: enough businesses are ready to email",
                        )
                        break
                except Exception:  # noqa: BLE001 - the check must not stop discovery
                    logger.exception("The discovery stop check failed")

        result.finished_at = utcnow()
        if batches == 0:
            logger.info("Discovery cycle: no due jobs")
        logger.info("Discovery cycle finished: %s", result.summary())
        return result

    def _fetch(self, spec: JobSpec, contactable_only: bool = False) -> object:
        return self.source.fetch_businesses(spec, contactable_only=contactable_only)


def build_default_engine(settings: DiscoverySettings) -> DiscoveryEngine:
    """Build the engine with the default OpenStreetMap source."""
    return DiscoveryEngine(source=OpenStreetMapSource(settings), settings=settings)
