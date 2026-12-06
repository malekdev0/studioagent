"""Tests for manual lead management and its protection from discovery."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from database.models import (
    BUSINESS_ACTIVITY_FAVORITE,
    Business,
    BUSINESS_ACTIVITY_NOTE,
    BUSINESS_ACTIVITY_STATUS,
    BUSINESS_ACTIVITY_TAG,
    LeadActivity,
)
from discovery.sources.base import RawBusiness
from leads.management import (
    ACTIVITY_LABELS,
    MAX_TAGS_PER_LEAD,
    activity_for,
    activity_label,
    known_tags,
    lead_stats,
    normalize_tag,
    parse_tags,
    serialize_tags,
    set_favorite,
    set_notes,
    set_status,
    set_tags,
    status_label,
    tag_condition,
    tags_of,
    toggle_favorite,
    validate_status,
)
from leads.manager import LeadManager, record_activity


def add_business(session, name: str = "Managed Cafe", **overrides):
    data = {
        "name": name,
        "category": "cafes",
        "country": "DE",
        "city": "Berlin",
        "source": "openstreetmap",
        "source_id": f"node/{name.lower().replace(' ', '-')}",
    }
    data.update(overrides)
    business = LeadManager(session).upsert(RawBusiness(**data)).business
    session.commit()
    return business


# ------------------------------------------------------------------- defaults
def test_new_lead_has_no_manual_data(session):
    business = add_business(session)
    assert business.status == "new"
    assert business.is_favorite is False
    assert business.tags is None
    assert business.notes is None
    assert activity_for(session, business.id) == []


# --------------------------------------------------------------------- status
def test_status_change_is_stored_and_recorded(session):
    business = add_business(session, "Status Cafe")

    assert set_status(session, business, "interested") is True
    session.commit()

    assert business.status == "interested"
    history = activity_for(session, business.id)
    assert len(history) == 1
    assert history[0].activity_type == BUSINESS_ACTIVITY_STATUS
    assert history[0].description == "New → Interested"


def test_setting_the_same_status_is_a_noop(session):
    business = add_business(session, "Same Cafe")
    assert set_status(session, business, "new") is False
    assert activity_for(session, business.id) == []

    set_status(session, business, "contacted")
    session.commit()
    assert set_status(session, business, "contacted") is False
    assert len(activity_for(session, business.id)) == 1


def test_unknown_status_is_rejected_without_changing_anything(session):
    business = add_business(session, "Bad Cafe")
    with pytest.raises(ValueError):
        set_status(session, business, "almost-client")
    with pytest.raises(ValueError):
        validate_status("")
    assert business.status == "new"
    assert activity_for(session, business.id) == []


def test_status_labels_fall_back_for_unknown_values():
    assert status_label("not_interested") == "Not interested"
    assert status_label("mystery") == "Mystery"
    assert status_label(None) == "Unknown"


# ------------------------------------------------------------------ favourites
def test_favourite_can_be_set_and_toggled(session):
    business = add_business(session, "Fav Cafe")

    assert set_favorite(session, business, True) is True
    session.commit()
    assert business.is_favorite is True
    assert set_favorite(session, business, True) is False

    assert toggle_favorite(session, business) is False
    session.commit()
    assert business.is_favorite is False

    history = activity_for(session, business.id)
    assert [entry.activity_type for entry in history] == [BUSINESS_ACTIVITY_FAVORITE] * 2
    assert history[0].description == "Removed from favourites"
    assert history[1].description == "Marked as favourite"


# ------------------------------------------------------------------------ tags
def test_tags_are_normalized_deduplicated_and_serialized(session):
    business = add_business(session, "Tagged Cafe")

    assert set_tags(session, business, " VIP, Berlin ,vip,, Café ") is True
    session.commit()

    assert business.tags == "vip, berlin, café"
    assert tags_of(business) == ["vip", "berlin", "café"]
    assert activity_for(session, business.id)[0].description == "Tags: vip, berlin, café"

    assert set_tags(session, business, ["vip", "berlin", "café"]) is False

    set_tags(session, business, [])
    session.commit()
    assert business.tags is None
    assert tags_of(business) == []


def test_tags_are_validated(session):
    business = add_business(session, "Validated Cafe")
    with pytest.raises(ValueError):
        normalize_tag("  ,  ")
    with pytest.raises(ValueError):
        set_tags(session, business, "x" * 41)
    with pytest.raises(ValueError):
        parse_tags([f"tag{index}" for index in range(MAX_TAGS_PER_LEAD + 1)])

    assert business.tags is None
    assert activity_for(session, business.id) == []

    # Punctuation only means "no tags", which clears the field.
    set_tags(session, business, " , , ")
    session.commit()
    assert business.tags is None


def test_serialize_tags_helper():
    assert serialize_tags([]) is None
    assert serialize_tags(["a", "b"]) == "a, b"


def test_tag_filter_matches_whole_tags_only(session):
    vip = add_business(session, "Vip Cafe")
    vip_client = add_business(session, "Vip Client Cafe")
    berlin = add_business(session, "Berlin Cafe")

    set_tags(session, vip, "vip")
    set_tags(session, vip_client, "vip client, berlin")
    set_tags(session, berlin, "berlin")
    session.commit()

    def names(tag: str) -> set[str]:
        return {
            business.name
            for business in session.scalars(select(Business).where(tag_condition(tag))).all()
        }

    assert names("vip") == {"Vip Cafe"}
    assert names("berlin") == {"Vip Client Cafe", "Berlin Cafe"}
    assert names("vip client") == {"Vip Client Cafe"}
    assert names("VIP") == {"Vip Cafe"}


def test_known_tags_are_sorted_and_unique(session):
    first = add_business(session, "Tag One")
    second = add_business(session, "Tag Two")
    set_tags(session, first, "vip, berlin")
    set_tags(session, second, "berlin, follow up")
    session.commit()

    assert known_tags(session) == ["berlin", "follow up", "vip"]


# ----------------------------------------------------------------------- notes
def test_private_notes_are_stored_and_cleared(session):
    business = add_business(session, "Notes Cafe")

    assert set_notes(session, business, "  Call on Monday  ") is True
    session.commit()
    assert business.notes == "Call on Monday"
    assert activity_for(session, business.id)[0].description == "Note added"

    assert set_notes(session, business, "Call on Tuesday") is True
    session.commit()
    assert activity_for(session, business.id)[0].description == "Note updated"

    assert set_notes(session, business, "Call on Tuesday") is False
    assert set_notes(session, business, "   ") is True
    session.commit()
    assert business.notes is None
    assert activity_for(session, business.id)[0].description == "Note cleared"


# -------------------------------------------------------------------- activity
def test_activity_history_is_newest_first_and_bounded(session):
    business = add_business(session, "History Cafe")
    for index in range(5):
        record_activity(session, business, BUSINESS_ACTIVITY_NOTE, f"note {index}")
    session.commit()

    history = activity_for(session, business.id, limit=3)
    assert [entry.description for entry in history] == ["note 4", "note 3", "note 2"]
    assert activity_label(BUSINESS_ACTIVITY_TAG) == "Tags"
    assert activity_label("custom") == "Custom"
    assert set(ACTIVITY_LABELS) == {
        BUSINESS_ACTIVITY_STATUS,
        BUSINESS_ACTIVITY_NOTE,
        BUSINESS_ACTIVITY_TAG,
        BUSINESS_ACTIVITY_FAVORITE,
    }


# ------------------------------------------------------- discovery safety net
def _fill_manual_data(session, business):
    set_status(session, business, "contacted")
    set_favorite(session, business, True)
    set_tags(session, business, "vip, berlin")
    set_notes(session, business, "Spoke to the owner; send a quote.")
    session.commit()


def test_discovery_update_never_overwrites_manual_data(session):
    business = add_business(session, "Guarded Cafe", source_id="node/guarded")
    _fill_manual_data(session, business)

    manager = LeadManager(session)
    result = manager.upsert(
        RawBusiness(
            name="Guarded Cafe",
            category="cafes",
            country="DE",
            city="Berlin",
            address="New Street 5",
            phone="+49 30 999",
            website="https://guarded.example/",
            source="openstreetmap",
            source_id="node/guarded",
        )
    )
    session.commit()

    assert result.outcome == "updated"
    assert result.business.id == business.id
    # Source fields are refreshed …
    assert business.address == "New Street 5"
    assert business.phone == "+49 30 999"
    assert business.website == "https://guarded.example/"
    # … and manual lead data is untouched.
    assert business.status == "contacted"
    assert business.is_favorite is True
    assert business.tags == "vip, berlin"
    assert business.notes == "Spoke to the owner; send a quote."


def test_duplicate_discovery_never_overwrites_manual_data(session):
    business = add_business(session, "Duplicate Cafe", source_id="node/original")
    _fill_manual_data(session, business)

    result = LeadManager(session).upsert(
        RawBusiness(
            name="Duplicate Cafe",
            category="cafes",
            country="DE",
            city="Berlin",
            address="Elsewhere 1",
            source="other_source",
            source_id="way/1234",
        )
    )
    session.commit()

    assert result.outcome == "duplicate"
    assert result.business.id == business.id
    assert business.status == "contacted"
    assert business.is_favorite is True
    assert business.tags == "vip, berlin"
    assert business.notes == "Spoke to the owner; send a quote."
    assert business.address is None  # duplicate matches never rewrite source fields either


def test_manual_data_is_still_the_lead_count_after_rediscovery(session):
    business = add_business(session, "Counted Cafe", source_id="node/counted")
    _fill_manual_data(session, business)
    LeadManager(session).upsert(
        RawBusiness(
            name="Counted Cafe",
            category="cafes",
            country="DE",
            city="Berlin",
            source="openstreetmap",
            source_id="node/counted",
        )
    )
    session.commit()

    assert len(session.scalars(select(LeadActivity)).all()) == 4
    stats = lead_stats(session)
    assert stats.total == 1
    assert stats.active == 1
    assert stats.favourites == 1
    assert stats.tagged == 1
    assert stats.with_notes == 1
    assert stats.clients == 0
    assert stats.by_status == {"contacted": 1}
