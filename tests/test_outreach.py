"""Tests for contact handling and outreach guard rails. No network is used."""

from __future__ import annotations

from datetime import timedelta

import pytest

from config.settings import EMAIL_GAP_SECONDS, OutreachSettings
from database.models import OUTREACH_COPIED, OUTREACH_SENT, Business, OutreachMessage, utcnow
from discovery.sources.base import JobSpec
from discovery.sources.openstreetmap import OpenStreetMapSource
from inspection.website_checker import InspectionResult
from inspection.service import WebsiteInspectionService
from leads.contacts import (
    clean_email,
    extract_contacts,
    facebook_dm_link,
    facebook_page,
    instagram_dm_link,
    instagram_handle,
)
from services import outreach


def make_business(**overrides) -> Business:
    data = {
        "name": "Bakery Milo",
        "name_normalized": "bakery milo",
        "category": "bakeries",
        "country": "DE",
        "city": "Berlin",
        "source": "openstreetmap",
        "source_id": "node/1",
        "status": "new",
    }
    data.update(overrides)
    return Business(**data)


def test_the_gap_between_emails_is_fixed_at_two_seconds() -> None:
    assert EMAIL_GAP_SECONDS == 2
    assert OutreachSettings().min_seconds_between_sends == 2
    assert OutreachSettings(min_seconds_between_sends=0).min_seconds_between_sends == 2
    assert OutreachSettings(min_seconds_between_sends=30).min_seconds_between_sends == 2


def test_pending_email_targets_can_require_no_website(session) -> None:
    session.add_all(
        [
            make_business(
                name="No Site", source_id="node/1", email="a@no-site.de", website=None
            ),
            make_business(
                name="With Site",
                source_id="node/2",
                email="b@with-site.de",
                website="https://with-site.de",
            ),
            make_business(
                name="Already Messaged",
                source_id="node/3",
                email="c@done.de",
                contacted_at=utcnow(),
            ),
        ]
    )
    session.commit()

    settings = OutreachSettings()
    targets = outreach.pending_email_targets(session, settings, without_website=True)

    assert [business.name for business in targets] == ["No Site"]
    assert outreach.pending_email_count(session, settings, without_website=True) == 1
    assert outreach.pending_email_count(session, settings) == 2


# ------------------------------------------------------------------- contacts
def test_clean_email_accepts_real_addresses() -> None:
    assert clean_email("mailto:Hello@Bakery.de?subject=Hi") == "Hello@Bakery.de"
    assert clean_email("write to info@bakery.de today") == "info@bakery.de"


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "logo@2x.png",
        "name@example.com",
        "not-an-address",
        "background@image.jpg",
    ],
)
def test_clean_email_rejects_noise(value) -> None:
    assert clean_email(value) is None


def test_instagram_handle_normalisation() -> None:
    assert instagram_handle("@BakeryMilo") == "bakerymilo"
    assert instagram_handle("https://instagram.com/bakerymilo/?hl=en") == "bakerymilo"
    assert instagram_handle("instagram.com/bakerymilo") == "bakerymilo"
    assert instagram_handle("https://instagram.com/p/C1abc/") is None
    assert instagram_handle("https://example.com/bakery") is None


def test_facebook_page_normalisation_and_links() -> None:
    assert facebook_page("bakerymilo") == "https://www.facebook.com/bakerymilo"
    assert (
        facebook_page("https://www.facebook.com/bakerymilo/posts/123")
        == "https://www.facebook.com/bakerymilo"
    )
    assert (
        facebook_page("https://facebook.com/profile.php?id=12345")
        == "https://www.facebook.com/profile.php?id=12345"
    )
    assert facebook_page("https://facebook.com/sharer/sharer.php?u=x") is None
    assert instagram_dm_link("bakerymilo") == "https://ig.me/m/bakerymilo"
    assert (
        facebook_dm_link("https://www.facebook.com/bakerymilo")
        == "https://m.me/bakerymilo"
    )


def test_extract_contacts_from_page() -> None:
    html = """
    <html><body>
      <a href="mailto:hello@bakerymilo.de">Email us</a>
      <a href="https://www.instagram.com/bakerymilo/">Instagram</a>
      <a href="https://www.facebook.com/bakerymilo">Facebook</a>
      <img src="/logo@2x.png">
    </body></html>
    """
    contacts = extract_contacts(html, "https://bakerymilo.de")
    assert contacts["email"] == "hello@bakerymilo.de"
    assert contacts["instagram"] == "bakerymilo"
    assert contacts["facebook"] == "https://www.facebook.com/bakerymilo"


def test_extract_contacts_finds_plain_text_email() -> None:
    contacts = extract_contacts("<p>Reach us: orders@bakerymilo.de</p>")
    assert contacts["email"] == "orders@bakerymilo.de"
    assert contacts["instagram"] is None


# -------------------------------------------------------------------- routing
def test_priority_picks_the_best_available_channel() -> None:
    both = make_business(
        email="hello@bakerymilo.de",
        instagram="bakerymilo",
        facebook="https://www.facebook.com/bakerymilo",
    )
    route = outreach.route_for(both, ["instagram", "email", "facebook"])
    assert route is not None and route.channel == "instagram"
    assert route.contact == "@bakerymilo"
    assert route.link == "https://ig.me/m/bakerymilo"

    no_ig = make_business(email="hello@bakerymilo.de", facebook="https://www.facebook.com/x")
    route = outreach.route_for(no_ig, ["instagram", "email", "facebook"])
    assert route is not None and route.channel == "email"

    only_fb = make_business(facebook="https://www.facebook.com/x")
    route = outreach.route_for(only_fb, ["instagram", "email", "facebook"])
    assert route is not None and route.channel == "facebook"

    assert outreach.route_for(make_business(), ["instagram", "email", "facebook"]) is None


def test_user_priority_order_is_respected() -> None:
    business = make_business(
        email="hello@bakerymilo.de", instagram="bakerymilo"
    )
    route = outreach.route_for(business, ["email", "instagram", "facebook"])
    assert route is not None and route.channel == "email"


def test_templates_fill_known_placeholders() -> None:
    settings = OutreachSettings(
        sender_name="Sam",
        email_subject="Idea for {business}",
        email_body="Hi {business} in {city}, from {my_name}. {unknown}",
        dm_body="Hello {business}!",
    )
    business = make_business()
    subject, body = outreach.message_for(business, "email", settings)
    assert subject == "Idea for Bakery Milo"
    assert "Bakery Milo" in body and "Berlin" in body and "Sam" in body
    assert "{unknown}" in body
    dm_subject, dm_body = outreach.message_for(business, "instagram", settings)
    assert dm_subject == ""
    assert dm_body == "Hello Bakery Milo!"


# --------------------------------------------------------------------- guards
def test_contacted_business_is_not_contacted_twice() -> None:
    settings = OutreachSettings(recontact_days=0)
    business = make_business()
    assert outreach.can_contact(business, settings) is True

    business.contacted_at = utcnow()
    assert outreach.can_contact(business, settings) is False

    settings = OutreachSettings(recontact_days=30)
    business.contacted_at = utcnow() - timedelta(days=40)
    assert outreach.can_contact(business, settings) is True
    business.contacted_at = utcnow() - timedelta(days=3)
    assert outreach.can_contact(business, settings) is False


def test_log_message_marks_business_contacted(session) -> None:
    business = make_business()
    session.add(business)
    session.commit()
    route = outreach.route_for(business, ["email", "instagram", "facebook"])
    assert route is None
    business.email = "hello@bakerymilo.de"
    session.commit()
    route = outreach.route_for(business, ["email", "instagram", "facebook"])
    assert route is not None

    message = outreach.log_message(
        session, business, route, subject="Hi", body="Body", status=OUTREACH_SENT
    )
    session.commit()

    assert message.id is not None
    assert business.contacted_at is not None
    assert business.contacted_via == "email"
    assert business.status == "contacted"
    assert outreach.emails_sent_today(session) == 1
    assert outreach.emails_sent_today(session, now=utcnow() + timedelta(days=2)) == 0

    copied = outreach.log_message(
        session, business, route, body="Body", status=OUTREACH_COPIED
    )
    session.commit()
    assert copied.status == OUTREACH_COPIED


# ---------------------------------------------------------------- email sending
class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=30) -> None:
        self.host, self.port = host, port
        self.logged_in = None
        self.message = None
        self.quit_called = False
        FakeSMTP.instances.append(self)

    def starttls(self) -> None:
        self.tls = True

    def ehlo(self) -> None:
        return None

    def login(self, username, password) -> None:
        self.logged_in = (username, password)

    def send_message(self, message) -> None:
        self.message = message

    def quit(self) -> None:
        self.quit_called = True


def test_send_email_builds_a_message(monkeypatch) -> None:
    monkeypatch.delenv("STUDIOAGENT_SMTP_PASSWORD", raising=False)
    FakeSMTP.instances.clear()
    settings = OutreachSettings(
        sender_name="Sam",
        sender_email="sam@studio.example",
        smtp_host="smtp.gmail.com",
        smtp_port=465,
        smtp_username="login@studio.example",
        smtp_password="secret",
        smtp_security="ssl",
    )
    outreach.send_email(
        settings, "hello@bakerymilo.de", "Hello", "Body", smtp_factory=FakeSMTP
    )
    server = FakeSMTP.instances[0]
    assert server.host == "smtp.gmail.com" and server.port == 465
    assert server.logged_in == ("login@studio.example", "secret")
    assert server.message["To"] == "hello@bakerymilo.de"
    assert server.message["Subject"] == "Hello"
    assert "Sam" in server.message["From"]
    assert server.quit_called is True


def test_send_email_requires_a_password(monkeypatch) -> None:
    monkeypatch.delenv("STUDIOAGENT_SMTP_PASSWORD", raising=False)
    settings = OutreachSettings(smtp_username="login@studio.example")
    with pytest.raises(outreach.OutreachError):
        outreach.send_email(
            settings, "hello@bakerymilo.de", "Hi", "Body", smtp_factory=FakeSMTP
        )


def test_streamlit_secret_supplies_the_password(monkeypatch) -> None:
    """Streamlit Cloud secrets never reach os.environ, so read st.secrets too."""
    import sys
    from types import SimpleNamespace

    monkeypatch.delenv("STUDIOAGENT_SMTP_PASSWORD", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "streamlit",
        SimpleNamespace(secrets={"STUDIOAGENT_SMTP_PASSWORD": " from-secret "}),
    )
    FakeSMTP.instances.clear()
    settings = OutreachSettings(
        smtp_host="smtp.gmail.com", smtp_username="login@studio.example"
    )
    assert settings.email_ready is True
    outreach.send_email(
        settings, "hello@bakerymilo.de", "Hello", "Body", smtp_factory=FakeSMTP
    )
    assert FakeSMTP.instances[0].logged_in == (
        "login@studio.example",
        "from-secret",
    )


def test_send_email_reports_smtp_failure(monkeypatch) -> None:
    monkeypatch.delenv("STUDIOAGENT_SMTP_PASSWORD", raising=False)

    class Broken(FakeSMTP):
        def send_message(self, message):  # noqa: D401 - test double
            raise RuntimeError("mailbox full")

    settings = OutreachSettings(
        smtp_username="login@studio.example", smtp_password="secret"
    )
    with pytest.raises(outreach.OutreachError, match="mailbox full"):
        outreach.send_email(
            settings, "hello@bakerymilo.de", "Hi", "Body", smtp_factory=Broken
        )


# -------------------------------------------------------------- data collection
def test_openstreetmap_captures_contact_tags() -> None:
    source = OpenStreetMapSource(
        __import__("config.settings", fromlist=["DiscoverySettings"]).DiscoverySettings()
    )
    element = {
        "type": "node",
        "id": 42,
        "lat": 52.5,
        "lon": 13.4,
        "tags": {
            "name": "Bakery Milo",
            "shop": "bakery",
            "contact:email": "hello@bakerymilo.de",
            "contact:instagram": "@bakerymilo",
            "contact:facebook": "facebook.com/bakerymilo",
        },
    }
    job = JobSpec(
        id=1,
        source="openstreetmap",
        country="DE",
        region_key="DE-BE",
        region_name="Berlin",
        area_field="ISO3166-2",
        area_code="DE-BE",
        category="bakeries",
    )
    raw = source._parse_element(element, job)
    assert raw is not None
    assert raw.email == "hello@bakerymilo.de"
    assert raw.instagram == "bakerymilo"
    assert raw.facebook == "https://www.facebook.com/bakerymilo"


def test_inspection_stores_contacts_without_overwriting() -> None:
    business = make_business(email="known@bakerymilo.de")
    outcome = InspectionResult(
        url="https://bakerymilo.de",
        status="ok",
        email="found@bakerymilo.de",
        instagram="bakerymilo",
    )
    WebsiteInspectionService._store_contacts(business, outcome)
    assert business.email == "known@bakerymilo.de"
    assert business.instagram == "bakerymilo"


# ------------------------------------------------------------------ queue page
def test_queue_row_survives_a_business_with_no_contact() -> None:
    """Regression: the table raised on None.label with reachable-only off."""
    from dashboard.pages.outreach_page import queue_row

    row = queue_row(make_business(email=None, instagram=None, facebook=None), None, False)
    assert row["Method"] == "No contact"
    assert row["Contact"] == ""
    assert row["Send"] is False
    assert row["Business"] == "Bakery Milo"


def test_identity_values_are_stored_and_survive_a_partial_update(session) -> None:
    from config.settings import load_settings
    from dashboard.pages.outreach_page import save_identity

    save_identity(
        session,
        {
            "sender_name": "Zara Studio",
            "sender_email": "zara@studio.test",
            "sender_instagram": "@zarastudio",
            "sender_facebook": "https://facebook.com/zarastudio",
        },
    )
    stored = load_settings(session).outreach
    assert stored.sender_name == "Zara Studio"
    assert stored.sender_email == "zara@studio.test"
    assert stored.sender_instagram == "zarastudio"

    save_identity(session, {"sender_name": "Zara"})
    stored = load_settings(session).outreach
    assert stored.sender_name == "Zara"
    assert stored.sender_email == "zara@studio.test"
    assert stored.sender_instagram == "zarastudio"


def test_identity_rejects_a_bad_email_without_touching_the_saved_value(session) -> None:
    from config.settings import load_settings
    from dashboard.pages.outreach_page import save_identity

    save_identity(session, {"sender_email": "zara@studio.test"})
    with pytest.raises(Exception):
        save_identity(session, {"sender_email": "not-an-address"})
    assert load_settings(session).outreach.sender_email == "zara@studio.test"


def test_queue_row_shows_the_chosen_channel() -> None:
    from dashboard.pages.outreach_page import queue_row

    business = make_business(email="info@bakery.de")
    route = outreach.route_for(business, ["instagram", "email", "facebook"])
    row = queue_row(business, route, True)
    assert row["Method"] == "Email"
    assert row["Contact"] == "info@bakery.de"
    assert row["Send"] is True
