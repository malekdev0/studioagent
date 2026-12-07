"""Database, schema upgrade and settings persistence tests."""

from __future__ import annotations

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError

from config.settings import SETTINGS_KEY, default_settings, load_settings, save_settings
from database.migrations import ensure_schema
from database.models import Business, UserSettings
from leads.manager import LeadManager
from tests.conftest import make_business


def test_business_roundtrip(session):
    result = LeadManager(session).upsert(
        make_business(
            "Kaffeeklatsch",
            phone="+49 30 1234",
            website="www.kaffeeklatsch.de",
            address="Torstrasse 5, 10119 Berlin",
            latitude=52.53,
            longitude=13.40,
        )
    )
    session.commit()

    assert result.outcome == "created"
    assert result.business.id is not None

    business = session.scalar(select(Business))
    assert business.name == "Kaffeeklatsch"
    assert business.status == "new"
    assert business.website == "https://www.kaffeeklatsch.de"
    assert business.website_domain == "kaffeeklatsch.de"
    assert business.country == "DE"
    assert business.discovered_at is not None
    assert business.last_updated_at is not None


def test_source_record_identity_is_enforced(session):
    LeadManager(session).upsert(make_business("Cafe Eins", source_id="node/1"))
    session.commit()

    session.add(
        Business(
            name="Cafe Eins copy",
            name_normalized="cafe eins copy",
            source="openstreetmap",
            source_id="node/1",
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()

    assert session.scalar(select(func.count(Business.id))) == 1


def test_schema_upgrade_adds_missing_column(engine):
    with engine.begin() as connection:
        connection.exec_driver_sql('ALTER TABLE businesses DROP COLUMN "tags"')

    assert "tags" not in {column["name"] for column in inspect(engine).get_columns("businesses")}

    applied = ensure_schema(engine)

    assert any('"tags"' in statement for statement in applied)
    assert "tags" in {column["name"] for column in inspect(engine).get_columns("businesses")}


def test_settings_roundtrip(session):
    settings = default_settings()
    settings.discovery.max_jobs_per_cycle = 7
    settings.discovery.countries = ["DE", "FR"]
    save_settings(session, settings)

    loaded = load_settings(session)

    assert loaded.discovery.max_jobs_per_cycle == 7
    assert loaded.discovery.countries == ["DE", "FR"]


def test_invalid_stored_settings_fall_back_to_defaults(session):
    session.add(UserSettings(key=SETTINGS_KEY, value="{ this is not json"))
    session.commit()

    loaded = load_settings(session)

    assert loaded.discovery.max_jobs_per_cycle == 12
    assert loaded.discovery.countries


def test_invalid_country_code_is_rejected():
    from pydantic import ValidationError

    from config.settings import DiscoverySettings

    with pytest.raises(ValidationError):
        DiscoverySettings(countries=["DEUTSCHLAND"])


def test_search_minutes_must_be_one_of_the_offered_choices():
    from pydantic import ValidationError

    from config.settings import DiscoverySettings

    assert DiscoverySettings(search_minutes=10).search_minutes == 10
    for rejected in (1, 7):
        with pytest.raises(ValidationError):
            DiscoverySettings(search_minutes=rejected)


def test_stored_one_minute_search_is_upgraded(session):
    """A saved 1-minute window (no longer offered) becomes the 2-minute one."""
    import json

    payload = default_settings().model_dump()
    payload["discovery"]["search_minutes"] = 1
    session.add(UserSettings(key=SETTINGS_KEY, value=json.dumps(payload)))
    session.commit()

    loaded = load_settings(session)

    assert loaded.discovery.search_minutes == 2

    stored = session.scalar(select(UserSettings).where(UserSettings.key == SETTINGS_KEY))
    assert json.loads(stored.value)["discovery"]["search_minutes"] == 2
