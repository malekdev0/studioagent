"""Run one sample custom loop locally and list what discovery found.

Discovery only: the outreach step is never called, so no email leaves.
"""

from __future__ import annotations

import os
import sys

from config.settings import (
    LOOP_MODE_CUSTOM,
    DiscoverySettings,
    SchedulerSettings,
    default_settings,
    save_settings,
)
from database.connection import init_db, session_scope
from database.models import Business
from scheduler.tasks import run_discovery_until_target


GERMAN_STATES = (
    "DE-BW",
    "DE-BY",
    "DE-BE",
    "DE-BB",
    "DE-HB",
    "DE-HH",
    "DE-HE",
    "DE-MV",
    "DE-NI",
    "DE-NW",
    "DE-RP",
    "DE-SL",
    "DE-SN",
    "DE-ST",
    "DE-SH",
    "DE-TH",
)


def seed_areas(session, settings) -> None:
    """Queue one job per German state and category, without the listing query."""
    from database.models import DiscoveryJob, JobStatus, utcnow

    now = utcnow()
    for code in GERMAN_STATES:
        for category in settings.discovery.effective_categories:
            session.add(
                DiscoveryJob(
                    source="openstreetmap",
                    country="DE",
                    region_key=code,
                    region_name=code,
                    area_field="ISO3166-2",
                    area_code=code,
                    category=category,
                    status=JobStatus.PENDING,
                    attempts=0,
                    next_run=now,
                )
            )
    session.commit()


def main() -> int:
    init_db()
    settings = default_settings()
    endpoint = os.environ.get("STUDIOAGENT_OVERPASS", "").strip()
    settings.discovery = DiscoverySettings(
        countries=["DE"],
        search_minutes=2,
        max_jobs_per_cycle=12,
        concurrency=4,
        result_limit_per_job=50,
        **({"overpass_endpoint": endpoint} if endpoint else {}),
    )
    settings.scheduler = SchedulerSettings(
        loop_mode=LOOP_MODE_CUSTOM,
        custom_emails=30,
        auto_repeat=False,
    )
    settings.discovery.auto_build_plan = False
    with session_scope() as session:
        save_settings(session, settings)
        seed_areas(session, settings)

    outcome = run_discovery_until_target()
    print("\nRESULT:", outcome.summary)
    print("DETAILS:", outcome.details)

    with session_scope() as session:
        rows = session.query(Business).order_by(Business.id).all()
        print(f"\nBUSINESSES IN DATABASE: {len(rows)}")
        for b in rows:
            print(
                "\t".join(
                    [
                        str(b.id),
                        b.name or "",
                        b.category or "",
                        b.city or "",
                        b.email or "",
                        b.website or "",
                        b.instagram or "",
                        b.source_id or "",
                    ]
                )
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
