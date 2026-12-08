"""The recurring jobs the scheduler runs.

Each task opens its own database session and reads the settings stored there at
run time, so a change made in the dashboard applies to the next run without
restarting anything. Network work stays inside the existing engines and
inspection service; this module only orchestrates them.

Tasks raise on failure: the scheduler catches the exception, records it against
the run and keeps the schedule alive.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from config.settings import load_settings
from database.connection import session_scope
from discovery.engine import build_default_engine
from inspection.service import WebsiteInspectionService
from inspection.website_checker import WebsiteChecker
from opportunities.engine import OpportunityEngine
from scheduler import progress
from services import persistence

logger = logging.getLogger(__name__)

STEP_DISCOVERY = "Discovery"
STEP_INSPECTION = "Website inspection"
STEP_SCORING = "Lead scoring"


@dataclass(frozen=True)
class TaskOutcome:
    """What one task run did, in a form the monitoring log can store."""

    summary: str
    details: dict[str, int] = field(default_factory=dict)


def run_discovery_cycle() -> TaskOutcome:
    """Run one bounded discovery cycle against the configured source."""
    with session_scope() as session:
        settings = load_settings(session)
        engine = build_default_engine(settings.discovery)
        try:
            result = engine.run_cycle(
                session, on_progress=progress.reporter(STEP_DISCOVERY, unit="s")
            )
        finally:
            engine.source.close()

    summary = result.summary()
    if result.jobs_planned:
        summary += f" ({result.jobs_planned} new job(s) planned)"
    if result.recovered_jobs:
        summary += f" ({result.recovered_jobs} interrupted job(s) recovered)"
    if result.revived_jobs:
        summary += f" ({result.revived_jobs} failed job(s) requeued)"
    _checkpoint("discovery cycle")
    return TaskOutcome(
        summary,
        {
            "jobs_run": result.jobs_run,
            "businesses_created": result.businesses_created,
            "businesses_updated": result.businesses_updated,
            "duplicates_skipped": result.duplicates_skipped,
            "records_rejected": result.records_rejected,
            "failures": len(result.failures),
        },
    )


def run_inspection_batch() -> TaskOutcome:
    """Inspect one bounded batch of websites that are due."""
    with session_scope() as session:
        settings = load_settings(session)
        if not settings.inspection.enabled:
            return TaskOutcome(
                "Website inspection is disabled in the inspection settings.",
                {"sites_selected": 0},
            )

        checker = WebsiteChecker(settings.inspection)
        service = WebsiteInspectionService(checker, settings.inspection)
        try:
            result = service.run(
                session,
                exclude_categories=settings.discovery.excluded_categories,
                on_progress=progress.reporter(STEP_INSPECTION),
            )
        finally:
            service.close()

    if result.sites_selected == 0:
        summary = "No websites were due for inspection."
    else:
        summary = result.summary()
        if result.failures:
            summary += f" ({len(result.failures)} site(s) could not be inspected)"
    _checkpoint("website inspection")
    return TaskOutcome(
        summary,
        {
            "sites_selected": result.sites_selected,
            "sites_inspected": result.sites_inspected,
            "sites_ok": result.sites_ok,
            "sites_failed": result.sites_failed,
            "sites_blocked": result.sites_blocked,
            "broken_links_found": result.broken_links_found,
        },
    )


def run_opportunity_analysis() -> TaskOutcome:
    """Score every lead whose data changed since its last analysis."""
    with session_scope() as session:
        settings = load_settings(session)
        engine = OpportunityEngine(settings.scoring)
        result = engine.run(
            session,
            exclude_categories=settings.discovery.excluded_categories,
            on_progress=progress.reporter(STEP_SCORING),
        )

    if result.leads_selected == 0:
        summary = "No leads were due for scoring."
    else:
        summary = result.summary()
        if result.failures:
            summary += f" ({len(result.failures)} lead(s) could not be scored)"
    _checkpoint("lead scoring")
    return TaskOutcome(
        summary,
        {
            "leads_analyzed": result.leads_analyzed,
            "opportunities_found": result.opportunities_found,
            "hot_leads": result.hot_leads,
            "warm_leads": result.warm_leads,
            "scores_changed": result.scores_changed,
        },
    )


def _loop_steps():
    """The loop's steps in order. Read at run time so tests can patch them."""
    return (
        (STEP_DISCOVERY, run_discovery_cycle),
        (STEP_INSPECTION, run_inspection_batch),
        (STEP_SCORING, run_opportunity_analysis),
    )


def run_full_loop() -> TaskOutcome:
    """Run discovery, inspection and scoring back to back, as one scheduled run.

    A step that fails is recorded and the loop continues with the next one, so
    one unreachable website or an Overpass outage never stops the pipeline. The
    run only fails when every step failed.
    """
    steps = _loop_steps()
    parts: list[str] = []
    details: dict[str, int] = {}
    failures = 0

    progress.begin_loop([label for label, _runner in steps])

    for label, runner in steps:
        progress.start_step(label)
        try:
            outcome = runner()
        except Exception as exc:  # noqa: BLE001 - keep the rest of the loop going
            failures += 1
            logger.exception("%s step failed inside the loop", label)
            message = f"{label} failed ({type(exc).__name__}: {exc})"
            parts.append(message)
            progress.finish_step(label, summary=message, failed=True)
            continue

        parts.append(f"{label}: {outcome.summary}")
        progress.finish_step(label, summary=outcome.summary)
        prefix = label.lower().replace(" ", "_")
        for key, value in outcome.details.items():
            try:
                details[f"{prefix}.{key}"] = int(value)
            except (TypeError, ValueError):  # pragma: no cover - counts are always numeric
                continue

    summary = " · ".join(parts)
    if failures and failures == len(steps):
        progress.finish_loop(summary, failed=True)
        raise RuntimeError(f"Every loop step failed: {summary}")
    progress.finish_loop(summary)
    _checkpoint("autopilot loop")
    return TaskOutcome(summary, details)


def _checkpoint(reason: str) -> None:
    """Save a snapshot of the database after work that changed it.

    Never raises: a slow or unavailable backup host must not fail a loop.
    """
    try:
        persistence.autosave(reason)
    except Exception:  # noqa: BLE001 - saving is best effort
        logger.exception("Database checkpoint failed")
