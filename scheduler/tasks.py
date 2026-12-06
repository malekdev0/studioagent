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

logger = logging.getLogger(__name__)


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
            result = engine.run_cycle(session)
        finally:
            engine.source.close()

    summary = result.summary()
    if result.jobs_planned:
        summary += f" ({result.jobs_planned} new job(s) planned)"
    if result.recovered_jobs:
        summary += f" ({result.recovered_jobs} interrupted job(s) recovered)"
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
            result = service.run(session)
        finally:
            service.close()

    if result.sites_selected == 0:
        summary = "No websites were due for inspection."
    else:
        summary = result.summary()
        if result.failures:
            summary += f" ({len(result.failures)} site(s) could not be inspected)"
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
