"""Tests for opportunity rules, scoring and the analysis engine."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from config.settings import AppSettings, ScoringSettings
from database.models import (
    Business,
    LeadScore,
    Opportunity,
    WebsiteInspection,
    utcnow,
)
from discovery.sources.base import RawBusiness
from inspection.website_checker import (
    INSPECTION_BLOCKED,
    INSPECTION_ERROR,
    INSPECTION_OK,
)
from leads.manager import LeadManager
from opportunities.engine import (
    OpportunityEngine,
    analysis_stats,
    latest_score_for,
    opportunities_for,
    opportunity_counts_by_rule,
)
from opportunities.rules import RULE_BY_KEY, detect_opportunities, rule_label
from opportunities.scoring import (
    COLD,
    HOT,
    LOW,
    WARM,
    MAX_OPPORTUNITY_POINTS,
    priority_for,
    score_business,
)


def add_business(
    session,
    name: str = "Cafe Test",
    category: str = "cafes",
    website: str | None = None,
    **overrides,
) -> Business:
    data = {
        "name": name,
        "category": category,
        "country": "DE",
        "city": "Berlin",
        "address": None,
        "phone": None,
        "website": website,
        "source": "openstreetmap",
        "source_id": f"node/{name.lower().replace(' ', '-')}",
    }
    data.update(overrides)
    business = LeadManager(session).upsert(RawBusiness(**data)).business
    session.commit()
    return business


def add_inspection(session, business: Business, **flags) -> WebsiteInspection:
    data = {
        "status": INSPECTION_OK,
        "https_enabled": True,
        "mobile_indicators": True,
        "contact_page_found": True,
        "booking_found": True,
        "ordering_found": True,
        "ecommerce_found": True,
        "broken_links": 0,
        "inspection_details": "{}",
        "inspected_at": utcnow(),
    }
    data.update(flags)
    row = WebsiteInspection(business_id=business.id, **data)
    session.add(row)
    session.commit()
    return row


def categories(business: Business, inspection=None) -> set[str]:
    return {draft.category for draft in detect_opportunities(business, inspection)}


# ------------------------------------------------------------------------- rules
def test_business_without_website_gets_one_high_confidence_need(session):
    business = add_business(session, "No Site Bakery", category="bakeries")
    drafts = detect_opportunities(business)
    assert [draft.category for draft in drafts] == ["missing_website"]
    assert drafts[0].confidence == "high"
    assert "no website" in drafts[0].evidence.lower()


def test_social_profile_counts_as_no_owned_website(session):
    business = add_business(
        session, "Social Salon", category="hair_salons", website="https://www.facebook.com/socialsalon"
    )
    found = categories(business)
    assert "social_only_website" in found
    assert "missing_website" not in found


def test_unreachable_site_is_detected_with_the_error_as_evidence(session):
    business = add_business(session, "Down Studio", website="https://down.example/")
    inspection = add_inspection(
        session,
        business,
        status=INSPECTION_ERROR,
        inspection_details=json.dumps({"error": "HTTP 503"}),
    )
    drafts = detect_opportunities(business, inspection)
    assert [draft.category for draft in drafts] == ["site_unreachable"]
    assert "503" in drafts[0].evidence


def test_site_quality_rules_fire_from_inspection_flags(session):
    business = add_business(
        session, "Dentist One", category="dentists", website="http://dentist.example/"
    )
    inspection = add_inspection(
        session,
        business,
        https_enabled=False,
        mobile_indicators=False,
        contact_page_found=False,
        booking_found=False,
        broken_links=3,
    )
    found = categories(business, inspection)
    assert {
        "no_https",
        "not_mobile_friendly",
        "no_contact_page",
        "broken_links",
        "no_online_booking",
    } <= found
    # A dentist does not need a food ordering flow or a shop.
    assert "no_online_ordering" not in found
    assert "no_online_store" not in found


def test_category_specific_rules_respect_the_industry(session):
    restaurant = add_business(
        session, "Resto", category="restaurants", website="https://resto.example/"
    )
    restaurant_inspection = add_inspection(
        session, restaurant, booking_found=False, ordering_found=False
    )
    found = categories(restaurant, restaurant_inspection)
    assert "no_online_booking" in found
    assert "no_online_ordering" in found

    shop = add_business(
        session, "Clothes Shop", category="clothing_stores", website="https://shop.example/"
    )
    shop_inspection = add_inspection(session, shop, ecommerce_found=False)
    shop_found = categories(shop, shop_inspection)
    assert "no_online_store" in shop_found
    assert "no_online_booking" not in shop_found

    plumber = add_business(
        session, "Plumber", category="plumbers", website="https://plumber.example/"
    )
    plumber_inspection = add_inspection(session, plumber, booking_found=False, ordering_found=False)
    plumber_found = categories(plumber, plumber_inspection)
    assert "no_online_booking" not in plumber_found
    assert "no_online_ordering" not in plumber_found


def test_blocked_inspection_produces_no_site_judgements(session):
    business = add_business(session, "Blocked Cafe", website="https://blocked.example/")
    inspection = add_inspection(session, business, status=INSPECTION_BLOCKED)
    assert detect_opportunities(business, inspection) == []


def test_healthy_site_produces_no_opportunities(session):
    business = add_business(
        session, "Healthy Cafe", category="restaurants", website="https://healthy.example/"
    )
    inspection = add_inspection(session, business)
    assert detect_opportunities(business, inspection) == []


def test_rules_are_ordered_by_weight(session):
    business = add_business(
        session, "Everything Wrong", category="cafes", website="http://all.example/"
    )
    inspection = add_inspection(
        session,
        business,
        https_enabled=False,
        mobile_indicators=False,
        contact_page_found=False,
        booking_found=False,
        ordering_found=False,
        broken_links=4,
    )
    drafts = detect_opportunities(business, inspection)
    weights = [draft.weight for draft in drafts]
    assert weights == sorted(weights, reverse=True)
    assert drafts[0].category == "not_mobile_friendly"


# ----------------------------------------------------------------------- scoring
def test_priority_thresholds():
    assert priority_for(100) == HOT
    assert priority_for(65) == HOT
    assert priority_for(64) == WARM
    assert priority_for(45) == WARM
    assert priority_for(44) == COLD
    assert priority_for(25) == COLD
    assert priority_for(24) == LOW
    assert priority_for(0) == LOW


def test_score_is_bounded_and_explained(session):
    business = add_business(
        session,
        "Score Me",
        category="cafes",
        website="http://score.example/",
        phone="+49 30 123456",
        address="Main St 1",
    )
    inspection = add_inspection(
        session,
        business,
        https_enabled=False,
        mobile_indicators=False,
        contact_page_found=False,
        booking_found=False,
        ordering_found=False,
        broken_links=2,
    )
    drafts = detect_opportunities(business, inspection)
    result = score_business(business, drafts)
    assert 0 <= result.score <= 100
    assert result.priority in {HOT, WARM, COLD, LOW}
    assert "Score" in result.explanation and "/100" in result.explanation
    assert "Not mobile-friendly" in result.explanation
    assert result.opportunity_points == MAX_OPPORTUNITY_POINTS  # capped weighted sum
    assert result.contactability_points > 0
    assert result.status_adjustment == 0


def test_more_opportunities_score_higher(session):
    business = add_business(session, "Compare Me", category="cafes", website="https://c.example/")
    fewer = score_business(business, [])
    more = score_business(
        business,
        [
            draft
            for draft in detect_opportunities(
                business,
                add_inspection(session, business, https_enabled=False, mobile_indicators=False),
            )
        ],
    )
    assert more.score > fewer.score


def test_client_status_lowers_the_score(session):
    business = add_business(
        session,
        "Client Cafe",
        category="cafes",
        website=None,
        phone="+49 30 123456",
        address="Main St 1",
    )
    drafts = detect_opportunities(business)
    fresh = score_business(business, drafts)
    business.status = "client"
    client = score_business(business, drafts)
    assert client.score == fresh.score - 45
    assert "client" in client.explanation


# ------------------------------------------------------------------------ engine
def test_engine_persists_opportunities_and_score(session):
    business = add_business(session, "Persist Cafe", category="cafes", website=None)
    engine = OpportunityEngine(ScoringSettings(max_leads_per_run=10))
    result = engine.run(session)

    assert result.leads_selected == 1
    assert result.leads_analyzed == 1
    assert result.opportunities_found == 1

    stored = session.scalars(select(Opportunity)).all()
    assert len(stored) == 1
    assert stored[0].category == "missing_website"
    assert stored[0].description and stored[0].evidence
    assert stored[0].confidence == "high"

    score = latest_score_for(session, business.id)
    assert score is not None
    assert 0 <= score.score <= 100
    assert score.priority in {HOT, WARM, COLD, LOW}
    assert "No website" in (score.explanation or "")
    assert opportunities_for(session, business.id)[0].category == "missing_website"


def test_engine_is_idempotent_and_respects_staleness(session):
    add_business(session, "Idem Cafe", category="cafes", website=None)
    engine = OpportunityEngine(ScoringSettings(max_leads_per_run=10))

    first = engine.run(session)
    assert first.leads_selected == 1
    second = engine.run(session)
    assert second.leads_selected == 0

    assert len(session.scalars(select(Opportunity)).all()) == 1
    assert len(session.scalars(select(LeadScore)).all()) == 1

    forced = engine.run(session, force=True)
    assert forced.leads_selected == 1
    assert len(session.scalars(select(Opportunity)).all()) == 1
    # Unchanged scores are refreshed, not duplicated.
    assert len(session.scalars(select(LeadScore)).all()) == 1


def test_new_inspection_makes_a_lead_stale(session):
    business = add_business(
        session, "Inspected Cafe", category="restaurants", website="https://inspected.example/"
    )
    engine = OpportunityEngine(ScoringSettings(max_leads_per_run=10))
    engine.run(session)
    assert engine.select_targets(session) == []

    add_inspection(session, business, booking_found=False)
    targets = engine.select_targets(session)
    assert [target.id for target in targets] == [business.id]

    result = engine.run(session)
    assert result.leads_analyzed == 1
    assert "no_online_booking" in {row.category for row in opportunities_for(session, business.id)}


def test_data_change_creates_a_new_score_row_and_updates_opportunities(session):
    business = add_business(session, "Changing Cafe", category="cafes", website=None)
    engine = OpportunityEngine(ScoringSettings(max_leads_per_run=10))
    engine.run(session)
    before = latest_score_for(session, business.id)
    assert before is not None

    business.website = "https://changing.example/"
    session.commit()
    add_inspection(session, business)

    engine.run(session)
    scores = session.scalars(
        select(LeadScore).where(LeadScore.business_id == business.id)
    ).all()
    assert len(scores) == 2
    assert opportunities_for(session, business.id) == []


def test_engine_respects_batch_limit_and_preserves_unknown_opportunities(session):
    businesses = [
        add_business(session, f"Batch {index}", category="cafes", website=None)
        for index in range(3)
    ]
    session.add(
        Opportunity(
            business_id=businesses[0].id,
            category="manual_note",
            description="Added by a later feature",
            confidence="uncertain",
            detected_at=utcnow(),
        )
    )
    session.commit()

    engine = OpportunityEngine(ScoringSettings(max_leads_per_run=2))
    result = engine.run(session)
    assert result.leads_selected == 2
    assert result.leads_analyzed == 2

    manual = session.scalars(
        select(Opportunity).where(Opportunity.category == "manual_note")
    ).all()
    assert len(manual) == 1


def test_stats_and_grouped_counts(session):
    add_business(session, "Stat Cafe", category="cafes", website=None)
    add_business(session, "Stat Shop", category="clothing_stores", website=None)
    engine = OpportunityEngine(ScoringSettings(max_leads_per_run=10))
    engine.run(session)

    stats = analysis_stats(session)
    assert stats["total_businesses"] == 2
    assert stats["analysed"] == 2
    assert stats["opportunities"] == 2
    assert stats["leads_with_opportunities"] == 2
    assert 0 <= stats["average_score"] <= 100

    counts = dict(opportunity_counts_by_rule(session))
    assert counts["missing_website"] == 2
    assert rule_label("missing_website") == "No website"


def test_engine_isolates_a_failing_lead(session, monkeypatch):
    add_business(session, "Fine Cafe", category="cafes", website=None)
    broken = add_business(session, "Broken Cafe", category="cafes", website=None)

    engine = OpportunityEngine(ScoringSettings(max_leads_per_run=10))
    original = engine.analyze_business

    def flaky(session_arg, business, now=None):
        if business.id == broken.id:
            raise RuntimeError("simulated analysis failure")
        return original(session_arg, business, now)

    monkeypatch.setattr(engine, "analyze_business", flaky)
    result = engine.run(session)
    assert result.leads_analyzed == 1
    assert len(result.failures) == 1
    assert result.opportunities_found == 1


# ---------------------------------------------------------------------- settings
def test_scoring_settings_require_ordered_thresholds():
    assert ScoringSettings().hot_threshold > ScoringSettings().warm_threshold
    with pytest.raises(ValidationError):
        ScoringSettings(hot_threshold=40, warm_threshold=50, cold_threshold=20)


def test_legacy_settings_payload_gets_scoring_defaults():
    legacy = json.dumps({"version": 1, "discovery": {"countries": ["DE"], "categories": ["cafes"]}})
    settings = AppSettings.model_validate_json(legacy)
    assert settings.scoring.hot_threshold == 65
    assert settings.scoring.max_leads_per_run == 500


def test_rule_registry_is_consistent():
    for key, rule in RULE_BY_KEY.items():
        assert rule.key == key
        assert rule.weight > 0
        assert rule.confidence in {"high", "medium", "uncertain"}
