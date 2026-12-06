"""Duplicate detection tests.

The rules must merge the same real business across sources without merging two
different businesses that merely share a similar name.
"""

from __future__ import annotations

from sqlalchemy import func, select

from database.models import Business
from leads.manager import OUTCOME_CREATED, OUTCOME_DUPLICATE, OUTCOME_UPDATED, LeadManager
from tests.conftest import make_business


def _count(session) -> int:
    return int(session.scalar(select(func.count(Business.id))) or 0)


def test_same_source_record_updates_instead_of_duplicating(session):
    manager = LeadManager(session)
    first = manager.upsert(make_business("Cafe Eins", source_id="node/1", phone="+49 30 111"))
    session.commit()

    second = manager.upsert(make_business("Cafe Eins", source_id="node/1", phone="+49 30 222"))
    session.commit()

    assert first.outcome == OUTCOME_CREATED
    assert second.outcome == OUTCOME_UPDATED
    assert second.business.id == first.business.id
    assert second.business.phone == "+49 30 222"
    assert _count(session) == 1


def test_same_name_and_city_from_another_source_is_duplicate(session):
    manager = LeadManager(session)
    manager.upsert(make_business("Cafe Eins", source_id="node/1", website="cafe-eins.de"))
    session.commit()

    result = manager.upsert(make_business("Cafe Eins", source_id="way/99"))
    session.commit()

    assert result.outcome == OUTCOME_DUPLICATE
    assert _count(session) == 1


def test_same_name_in_a_different_city_is_a_different_business(session):
    manager = LeadManager(session)
    manager.upsert(make_business("Cafe Eins", city="Berlin"))
    session.commit()

    result = manager.upsert(make_business("Cafe Eins", city="Munich"))
    session.commit()

    assert result.outcome == OUTCOME_CREATED
    assert _count(session) == 2


def test_shared_name_without_city_and_different_addresses_is_not_merged(session):
    manager = LeadManager(session)
    manager.upsert(make_business("Cafe Central", city=None, address="Hauptstrasse 1"))
    session.commit()

    result = manager.upsert(
        make_business("Cafe Central", city=None, address="Nebenstrasse 42")
    )
    session.commit()

    assert result.outcome == OUTCOME_CREATED
    assert _count(session) == 2


def test_legal_suffix_variants_are_recognised_as_the_same_business(session):
    manager = LeadManager(session)
    manager.upsert(make_business("Acme Studio Ltd", city="Berlin"))
    session.commit()

    result = manager.upsert(make_business("Acme Studio", city="Berlin"))
    session.commit()

    assert result.outcome == OUTCOME_DUPLICATE
    assert _count(session) == 1


def test_same_domain_different_name_is_not_merged(session):
    manager = LeadManager(session)
    manager.upsert(make_business("Studio North", website="shared-hub.de"))
    session.commit()

    result = manager.upsert(make_business("Studio South", website="https://shared-hub.de"))
    session.commit()

    assert result.outcome == OUTCOME_CREATED
    assert _count(session) == 2


def test_chain_branches_sharing_a_domain_are_not_merged(session):
    manager = LeadManager(session)
    manager.upsert(make_business("Bakery Chain", city="Berlin", website="bakery.example"))
    session.commit()

    result = manager.upsert(make_business("Bakery Chain", city="Hamburg", website="bakery.example"))
    session.commit()

    assert result.outcome == OUTCOME_CREATED
    assert _count(session) == 2


def test_different_names_same_address_are_not_merged(session):
    manager = LeadManager(session)
    manager.upsert(make_business("Cafe Eins", address="Torstrasse 5"))
    session.commit()

    result = manager.upsert(make_business("Bistro Zwei", address="Torstrasse 5"))
    session.commit()

    assert result.outcome == OUTCOME_CREATED
    assert _count(session) == 2


def test_duplicate_does_not_overwrite_manual_lead_data(session):
    manager = LeadManager(session)
    original = manager.upsert(make_business("Cafe Eins", city="Berlin"))
    original.business.status = "contacted"
    original.business.notes = "Called on Monday"
    session.commit()

    manager.upsert(make_business("Cafe Eins", city="Berlin", phone="+49 30 999"))
    session.commit()

    business = session.scalar(select(Business))
    assert business.status == "contacted"
    assert business.notes == "Called on Monday"
