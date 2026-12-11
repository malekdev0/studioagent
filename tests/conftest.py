"""Shared test fixtures. Tests never touch the network."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from config.settings import DiscoverySettings
from database.migrations import ensure_schema
from discovery.sources.base import (
    DiscoverySource,
    FetchResult,
    JobSpec,
    RawBusiness,
    SourceError,
    Subdivision,
)

DEFAULT_SUBDIVISIONS = [
    Subdivision(code="DE-BE", name="Berlin", level="ISO3166-2"),
    Subdivision(code="DE-BY", name="Bavaria", level="ISO3166-2"),
]


@pytest.fixture()
def engine(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    ensure_schema(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def session(engine):
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    session = factory()
    yield session
    session.close()


@pytest.fixture()
def settings():
    return DiscoverySettings(
        countries=["DE"],
        categories=["cafes", "restaurants"],
        min_seconds_between_requests=0,
        result_limit_per_job=10,
        max_jobs_per_cycle=5,
        max_new_jobs_per_cycle=50,
        request_timeout_seconds=30,
    )


class FakeSource(DiscoverySource):
    """Deterministic source adapter used by engine/queue tests."""

    name = "openstreetmap"

    def __init__(
        self,
        subdivisions=None,
        businesses=None,
        fail=(),
    ) -> None:
        self.subdivisions = list(DEFAULT_SUBDIVISIONS if subdivisions is None else subdivisions)
        self.businesses = businesses or {}
        self.fail = set(fail)
        self.calls: list[JobSpec] = []
        self.contactable_only_calls: list[bool] = []
        self.subdivision_calls: list[str] = []

    def fetch_businesses(
        self, job: JobSpec, contactable_only: bool = False
    ) -> FetchResult:
        self.calls.append(job)
        self.contactable_only_calls.append(contactable_only)
        if (job.region_key, job.category) in self.fail:
            raise SourceError("simulated source failure")
        records = self.businesses.get((job.region_key, job.category), [])
        return FetchResult(businesses=[record.model_copy(deep=True) for record in records])

    def fetch_subdivisions(self, country: str) -> list[Subdivision]:
        self.subdivision_calls.append(country)
        return list(self.subdivisions)


@pytest.fixture()
def fake_source():
    return FakeSource()


def make_business(name: str = "Cafe Test", **overrides) -> RawBusiness:
    data = {
        "name": name,
        "category": "cafes",
        "country": "DE",
        "city": "Berlin",
        "source": "openstreetmap",
        "source_id": f"node/{uuid.uuid4().hex[:12]}",
    }
    data.update(overrides)
    return RawBusiness(**data)
