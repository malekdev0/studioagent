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
import time
from dataclasses import dataclass, field
from typing import Optional

from config.settings import (
    EMAIL_GAP_SECONDS,
    LOOP_MODE_CUSTOM,
    LOOP_MODE_TARGET,
    load_settings,
)
from database.connection import session_scope
from database.models import OUTREACH_EMAIL, OUTREACH_FAILED, OUTREACH_SENT
from discovery.engine import CycleResult, build_default_engine
from inspection.service import WebsiteInspectionService
from inspection.website_checker import WebsiteChecker
from opportunities.engine import OpportunityEngine
from scheduler import progress
from services import outreach, persistence

logger = logging.getLogger(__name__)

STEP_DISCOVERY = "Discovery"
STEP_INSPECTION = "Website inspection"
STEP_SCORING = "Lead scoring"
STEP_OUTREACH = "Email outreach"

# The target loop ("100-loop") keeps searching until enough businesses without
# a website are ready to email. These caps stop it from searching for ever when
# the source has nothing left to give.
MAX_TARGET_CYCLES = 10
MAX_TARGET_MINUTES = 60


@dataclass(frozen=True)
class TaskOutcome:
    """What one task run did, in a form the monitoring log can store."""

    summary: str
    details: dict[str, int] = field(default_factory=dict)


def _run_discovery_cycle(
    on_progress=None,
    stop_when_ready: Optional[int] = None,
    contactable_only: bool = False,
) -> CycleResult:
    """Run one bounded discovery cycle against the configured source.

    With ``stop_when_ready`` the cycle ends on the first batch that leaves that
    many businesses without a website ready to email, instead of using the whole
    search window on leads that cannot be messaged today.
    """
    with session_scope() as session:
        settings = load_settings(session)
        engine = build_default_engine(settings.discovery)
        should_stop = None
        if stop_when_ready:
            hidden = list(settings.discovery.excluded_categories)

            def should_stop() -> bool:
                return _ready_to_email(session, settings, hidden) >= stop_when_ready

        try:
            return engine.run_cycle(
                session,
                on_progress=on_progress,
                should_stop=should_stop,
                contactable_only=contactable_only,
            )
        finally:
            engine.source.close()


def _discovery_summary(result: CycleResult) -> str:
    summary = result.summary()
    if result.jobs_planned:
        summary += f" ({result.jobs_planned} new job(s) planned)"
    if result.recovered_jobs:
        summary += f" ({result.recovered_jobs} interrupted job(s) recovered)"
    if result.revived_jobs:
        summary += f" ({result.revived_jobs} failed job(s) requeued)"
    return summary


def _discovery_details(result: CycleResult) -> dict[str, int]:
    return {
        "jobs_run": result.jobs_run,
        "businesses_created": result.businesses_created,
        "businesses_updated": result.businesses_updated,
        "websites_found": result.websites_found,
        "duplicates_skipped": result.duplicates_skipped,
        "records_rejected": result.records_rejected,
        "failures": len(result.failures),
    }


def run_discovery_cycle() -> TaskOutcome:
    """Run one bounded discovery cycle against the configured source."""
    result = _run_discovery_cycle(progress.reporter(STEP_DISCOVERY, unit="s"))
    _checkpoint("discovery cycle")
    return TaskOutcome(_discovery_summary(result), _discovery_details(result))


def _ready_to_email(session, settings, exclude_categories) -> int:
    """Businesses without a website that published an email and were not messaged."""
    return outreach.pending_email_count(
        session,
        settings.outreach,
        exclude_categories=exclude_categories,
        without_website=True,
    )


def _target_count(scheduler) -> int:
    """How many businesses the 100-loop or the custom loop wants ready."""
    if scheduler.loop_mode == LOOP_MODE_CUSTOM:
        return max(1, int(scheduler.custom_emails))
    return max(1, int(scheduler.target_emails))


def _is_target_loop(mode: str) -> bool:
    """True for the loop types that search until a count is reached."""
    return mode in (LOOP_MODE_TARGET, LOOP_MODE_CUSTOM)


def _email_allowance(settings, sent_today: int) -> int:
    """How many emails this run may send, after the daily limit and the loop type."""
    remaining = max(0, settings.outreach.daily_limit - sent_today)
    if _is_target_loop(settings.scheduler.loop_mode):
        remaining = min(remaining, _target_count(settings.scheduler))
    return remaining


def run_discovery_until_target() -> TaskOutcome:
    """Search until enough businesses without a website are ready to email.

    The daily email limit is the reason for this loop: searching for hundreds of
    businesses when only the first 100 can be messaged wastes time and source
    requests. The target comes from the settings (the "100-loop" or the custom
    loop, which sets its own number of emails).
    """
    with session_scope() as session:
        settings = load_settings(session)
        target = _target_count(settings.scheduler)
        hidden = list(settings.discovery.excluded_categories)
        found = _ready_to_email(session, settings, hidden)

    progress.update_step(
        STEP_DISCOVERY,
        done=found,
        total=max(found, target),
        note=f"{found} of {target} businesses ready to email",
    )

    cycles = 0
    created = 0
    stalled = 0
    deadline = time.monotonic() + MAX_TARGET_MINUTES * 60

    while found < target and cycles < MAX_TARGET_CYCLES and time.monotonic() < deadline:
        cycles += 1
        start_count = found

        def report(_done, _total, note: str = "", start_count=start_count) -> None:
            detail = f"{start_count} of {target} businesses ready to email"
            progress.update_step(
                STEP_DISCOVERY,
                done=start_count,
                total=target,
                note=f"{detail} · {note}" if note else detail,
            )

        # The target is a number of emails, so only ask the source for
        # businesses that have an email and no website. This is the difference
        # between a few ready leads per hundred records and nearly all of them.
        result = _run_discovery_cycle(
            report, stop_when_ready=target, contactable_only=True
        )
        created += result.businesses_created
        with session_scope() as session:
            found = _ready_to_email(session, settings, hidden)
        progress.update_step(
            STEP_DISCOVERY,
            done=found,
            total=max(found, target),
            note=f"{found} of {target} businesses ready to email",
        )

        if found <= start_count:
            # The search found no new business that can be emailed. Two such
            # cycles in a row mean more searching would only burn requests.
            stalled += 1
            if stalled >= 2:
                break
        else:
            stalled = 0

    if found < target:
        # Do not claim a full bar: this loop stopped before it reached the target.
        progress.update_step(
            STEP_DISCOVERY,
            done=found,
            total=found,
            note=f"{found} of {target} businesses ready to email",
        )

    _checkpoint("discovery to target")

    if found >= target:
        summary = (
            f"{found} businesses without a website are ready to email "
            f"(target {target}) after {cycles} search cycle(s) and {created} new business(es)."
        )
    else:
        summary = (
            f"Stopped at {found} of {target} businesses ready to email after "
            f"{cycles} search cycle(s) and {created} new business(es); the source "
            "has nothing more to give right now."
        )
    return TaskOutcome(
        summary,
        {
            "ready_to_email": found,
            "target": target,
            "search_cycles": cycles,
            "businesses_created": created,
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


def run_outreach_batch() -> TaskOutcome:
    """Email the businesses without a website, with the saved template.

    Only businesses that published an email and have no website are messaged:
    the offer is a website, so a business that already has one is not a lead.
    Runs only when the user turned automatic email on. Every send is inside the
    daily cap and logged, and one failing address never stops the batch. The
    message is the same template the Outreach page uses.
    """
    with session_scope() as session:
        settings = load_settings(session)
        o = settings.outreach
        empty = {"emails_sent": 0, "emails_failed": 0}
        if not o.auto_send:
            return TaskOutcome(
                "Automatic email is off, so no email was sent.", dict(empty)
            )
        if not o.email_ready:
            return TaskOutcome(
                "Automatic email is on, but the email settings are incomplete "
                "(host, username or password is missing).",
                dict(empty),
            )

        remaining = _email_allowance(settings, outreach.emails_sent_today(session))
        if remaining == 0:
            return TaskOutcome(
                f"Today's limit of {o.daily_limit} email(s) is already reached.",
                dict(empty),
            )

        targets = outreach.pending_email_targets(
            session,
            o,
            exclude_categories=settings.discovery.excluded_categories,
            limit=remaining,
            without_website=True,
        )
        if not targets:
            return TaskOutcome(
                "No business without a website is waiting for a message.",
                dict(empty),
            )

        report = progress.reporter(STEP_OUTREACH)
        sent = failed = 0
        last_error = ""
        total = len(targets)
        report(0, total, f"Emailing {total} business(es)")
        for index, business in enumerate(targets, start=1):
            route = outreach.ContactRoute(
                channel=OUTREACH_EMAIL, contact=(business.email or "").strip()
            )
            subject, body = outreach.message_for(business, OUTREACH_EMAIL, o)
            try:
                outreach.send_email(o, route.contact, subject, body)
            except Exception as exc:  # noqa: BLE001 - one address must not stop the batch
                last_error = str(exc)
                outreach.log_message(
                    session,
                    business,
                    route,
                    subject=subject,
                    body=body,
                    status=OUTREACH_FAILED,
                    detail=last_error,
                )
                failed += 1
            else:
                outreach.log_message(
                    session,
                    business,
                    route,
                    subject=subject,
                    body=body,
                    status=OUTREACH_SENT,
                )
                sent += 1
            session.commit()
            report(index, total, f"Emailed {sent} of {total}")
            if index < total:
                # The same fixed pause for every loop type.
                time.sleep(EMAIL_GAP_SECONDS)

    _checkpoint("automatic email")
    if sent == 0 and failed == 0:
        summary = "No email was sent."
    else:
        summary = f"Sent {sent} email(s) automatically."
    if failed:
        summary += f" {failed} failed ({last_error[:200]})"
    return TaskOutcome(summary, {"emails_sent": sent, "emails_failed": failed})


def _loop_mode() -> str:
    """The loop type stored in the settings, read when the loop starts."""
    with session_scope() as session:
        return load_settings(session).scheduler.loop_mode


def _loop_steps():
    """The loop's steps in order. Read at run time so tests can patch them."""
    discovery = (
        run_discovery_until_target
        if _is_target_loop(_loop_mode())
        else run_discovery_cycle
    )
    return (
        (STEP_DISCOVERY, discovery),
        (STEP_INSPECTION, run_inspection_batch),
        (STEP_SCORING, run_opportunity_analysis),
        (STEP_OUTREACH, run_outreach_batch),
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
