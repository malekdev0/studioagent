"""Run one custom loop over saved OpenStreetMap records, without Overpass.

The records are real OpenStreetMap businesses downloaded earlier (name, email,
tags). This script replays them through the normal loop: discovery, the website
probe, the ready-to-email count and the stop rule. No email is sent.
"""

from __future__ import annotations

import json
import sys

from config.settings import (
    LOOP_MODE_CUSTOM,
    DiscoverySettings,
    SchedulerSettings,
    default_settings,
    save_settings,
)
from database.connection import init_db, session_scope
from database.models import Business, DiscoveryJob, JobStatus, utcnow
from discovery.sources.base import (
    DiscoverySource,
    FetchResult,
    RawBusiness,
    Subdivision,
)


class SavedRecordsSource(DiscoverySource):
    """Serves records from a saved JSON file once, like one Overpass answer."""

    name = "openstreetmap"

    def __init__(self, records: list[RawBusiness]) -> None:
        self.records = records
        self.served = False

    def fetch_businesses(self, job, contactable_only: bool = False) -> FetchResult:
        if self.served:
            return FetchResult()
        self.served = True
        return FetchResult(businesses=self.records)

    def fetch_subdivisions(self, country: str) -> list[Subdivision]:
        return [Subdivision(code="DE-BB", name="Brandenburg", level="ISO3166-2")]


def main(path: str) -> int:
    data = json.load(open(path))
    records = [
        RawBusiness(
            name=row["name"],
            category=row["category"],
            country="DE",
            city=row.get("city"),
            email=row["email"],
            instagram=row.get("instagram"),
            facebook=row.get("facebook"),
            latitude=float(row["lat"]) if row.get("lat") else None,
            longitude=float(row["lon"]) if row.get("lon") else None,
            source="openstreetmap",
            source_id=row["osm"],
            extra={k: str(v) for k, v in row["tags"].items()},
        )
        for row in data
    ]
    print(f"records: {len(records)}")

    init_db()
    settings = default_settings()
    settings.discovery = DiscoverySettings(countries=["DE"], auto_build_plan=False)
    settings.scheduler = SchedulerSettings(
        loop_mode=LOOP_MODE_CUSTOM, custom_emails=30, auto_repeat=False
    )
    with session_scope() as session:
        save_settings(session, settings)
        now = utcnow()
        for category in sorted({record.category for record in records}):
            session.add(
                DiscoveryJob(
                    source="openstreetmap",
                    country="DE",
                    region_key="DE-BB",
                    region_name="Brandenburg",
                    area_field="ISO3166-2",
                    area_code="DE-BB",
                    category=category,
                    status=JobStatus.PENDING,
                    attempts=0,
                    next_run=now,
                )
            )

    source = SavedRecordsSource(records)
    import scheduler.tasks as tasks

    def offline_engine(discovery_settings):
        from discovery.engine import DiscoveryEngine
        from discovery.website_probe import probe_email_website

        return DiscoveryEngine(
            source=source,
            settings=discovery_settings,
            website_probe=probe_email_website,
        )

    tasks.build_default_engine = offline_engine
    outcome = tasks.run_discovery_until_target()
    print("\nLOOP:", outcome.summary)
    print("DETAILS:", outcome.details)

    with session_scope() as session:
        rows = session.query(Business).order_by(Business.id).all()
        print(f"\nSTORED: {len(rows)}")
        for b in rows:
            print(
                "\t".join(
                    [
                        b.name or "",
                        b.city or "",
                        b.category or "",
                        b.email or "",
                        b.website or "NO WEBSITE",
                    ]
                )
            )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
