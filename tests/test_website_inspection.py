"""Tests for website inspection. No live network: httpx.MockTransport only."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from config.settings import AppSettings, InspectionSettings
from database.models import Business, WebsiteInspection, utcnow
from discovery.sources.base import RawBusiness
from inspection import feature_detector
from inspection.fetcher import DomainRateLimiter
from inspection.robots import parse_robots
from inspection.service import (
    WebsiteInspectionService,
    inspection_stats,
    latest_inspection_for,
)
from inspection.website_checker import (
    INSPECTION_BLOCKED,
    INSPECTION_ERROR,
    INSPECTION_INVALID,
    INSPECTION_OK,
    InspectionResult,
    WebsiteChecker,
)
from leads.manager import LeadManager

HOME_HTML = """<html><head><title>Café Test</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
</head><body>
<h1>Café Test</h1>
<a href="/contact">Contact us</a>
<a href="https://calendly.com/cafe-test">Book an appointment</a>
<a href="https://www.doordash.com/store/cafe-test">Order online</a>
<a href="/shop">Shop</a>
<div>Add to cart</div>
<a href="/menu">Menu</a>
<a href="/about">About</a>
</body></html>"""

CONTACT_HTML = """<html><head><title>Contact</title>
<meta name="viewport" content="width=device-width">
</head><body>
<h2>Contact</h2>
<p>Book an appointment online.</p>
<a href="tel:+123456">Call us</a>
</body></html>"""


def inspection_settings(**overrides) -> InspectionSettings:
    data = {
        "min_seconds_between_requests": 0.0,
        "request_timeout_seconds": 5,
        "max_pages_per_site": 2,
        "max_links_to_check": 10,
    }
    data.update(overrides)
    return InspectionSettings(**data)


def html_response(body: str, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status, text=body, headers={"content-type": "text/html; charset=utf-8"}
    )


def make_transport(routes, log: list[str] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if log is not None:
            log.append(f"{request.method} {url}")
        route = routes.get(url)
        if route is None:
            return httpx.Response(404, text="missing")
        if callable(route):
            return route(request)
        return route

    return httpx.MockTransport(handler)


def add_business(session, name: str, website: str | None = None) -> Business:
    upsert = LeadManager(session).upsert(
        RawBusiness(
            name=name,
            category="cafes",
            country="DE",
            city="Berlin",
            website=website,
            source="openstreetmap",
            source_id=f"node/{name.lower().replace(' ', '-')}",
        )
    )
    session.commit()
    return upsert.business


class StubChecker:
    """Deterministic checker for service tests (no HTTP at all)."""

    def __init__(self, results: dict[str, InspectionResult] | None = None) -> None:
        self.results = results or {}
        self.calls: list[str] = []
        self.closed = False

    def inspect(self, url: str) -> InspectionResult:
        self.calls.append(url)
        return self.results.get(
            url,
            InspectionResult(
                url=url,
                status=INSPECTION_OK,
                https_enabled=True,
                mobile_indicators=True,
                contact_page_found=False,
                booking_found=False,
                ordering_found=False,
                ecommerce_found=False,
                broken_links=0,
                details={"final_url": url},
            ),
        )

    def close(self) -> None:
        self.closed = True


# ------------------------------------------------------------------- robots.txt
def test_robots_longest_match_and_allow_precedence():
    policy = parse_robots("User-agent: *\nDisallow: /\nAllow: /contact\n")
    assert not policy.allows("/")
    assert policy.allows("/contact")
    assert policy.allows("/contact/form")
    assert policy.allows("/kontakt") is False


def test_robots_wildcards_and_crawl_delay():
    policy = parse_robots(
        "User-agent: *\nDisallow: /*.pdf$\nDisallow: /private/\nCrawl-delay: 5\n"
    )
    assert not policy.allows("/file.pdf")
    assert policy.allows("/file.pdf?download=1")
    assert not policy.allows("/private/notes")
    assert policy.allows("/public")
    assert policy.crawl_delay == 5.0


def test_robots_uses_matching_agent_groups():
    text = (
        "User-agent: Googlebot\nDisallow: /\n\n"
        "User-agent: *\nDisallow: /admin\n"
    )
    policy = parse_robots(text, user_agent="StudioAgent/0.2")
    assert policy.allows("/")
    assert not policy.allows("/admin/page")


def test_robots_missing_file_allows_everything():
    policy = parse_robots("")
    assert policy.allows("/")
    assert policy.source == "missing"


def test_domain_rate_limiter_never_negative():
    limiter = DomainRateLimiter(0.0)
    limiter.wait("https://example.com/")
    limiter.set_min_seconds("example.com", -5)
    limiter.wait("https://example.com/")


# ------------------------------------------------------------ feature detection
def test_analyse_page_finds_contact_page_and_features():
    features = feature_detector.analyse_page(HOME_HTML, "https://cafe.example/")
    assert features.title == "Café Test"
    assert features.has_viewport and features.mobile_indicators
    assert features.contact_page_url == "https://cafe.example/contact"
    assert features.booking_evidence
    assert features.ordering_evidence
    assert features.ecommerce_evidence


def test_analyse_page_without_viewport_is_not_mobile():
    features = feature_detector.analyse_page(
        "<html><body><h1>Plain site</h1><p>Open Monday to Friday.</p></body></html>",
        "https://plain.example/",
    )
    assert features.mobile_indicators is False
    assert features.contact_page_url is None
    assert features.booking_evidence == []
    assert features.ordering_evidence == []
    assert features.ecommerce_evidence == []


def test_contact_page_prefers_contact_link_over_about():
    html = (
        '<html><body><a href="/about">About us</a>'
        '<a href="/kontakt/">Kontakt</a>'
        '<a href="/privacy">Privacy</a></body></html>'
    )
    features = feature_detector.analyse_page(html, "https://site.example/")
    assert features.contact_page_url == "https://site.example/kontakt/"
    assert feature_detector.is_same_site("https://www.site.example/x", "https://site.example/")


def test_merge_features_combines_evidence():
    homepage = feature_detector.analyse_page("<html><body>Book an appointment</body></html>", "https://x.example/")
    contact = feature_detector.analyse_page(
        "<html><body><p>Add to cart</p><a href='/shop'>Shop</a></body></html>",
        "https://x.example/contact",
    )
    merged = feature_detector.merge_features(homepage, contact)
    assert merged.booking_evidence and merged.ecommerce_evidence
    assert any(link.url == "https://x.example/shop" for link in merged.links)


# ---------------------------------------------------------------------- checker
def test_checker_inspects_realistic_site_and_finds_broken_link():
    log: list[str] = []
    routes = {
        "https://cafe.example/robots.txt": httpx.Response(
            200, text="User-agent: *\nAllow: /\n", headers={"content-type": "text/plain"}
        ),
        "https://cafe.example/": html_response(HOME_HTML),
        "https://cafe.example/contact": html_response(CONTACT_HTML),
        "https://cafe.example/about": html_response("<html><body>About</body></html>"),
        "https://cafe.example/shop": html_response("<html><body>Shop</body></html>"),
        "https://cafe.example/menu": httpx.Response(404, text="gone"),
    }
    checker = WebsiteChecker(inspection_settings(), transport=make_transport(routes, log))
    try:
        result = checker.inspect("https://cafe.example/")
    finally:
        checker.close()

    assert result.status == INSPECTION_OK
    assert result.http_status == 200
    assert result.https_enabled is True
    assert result.mobile_indicators is True
    assert result.contact_page_found is True
    assert result.booking_found is True
    assert result.ordering_found is True
    assert result.ecommerce_found is True
    assert result.broken_links == 1
    assert result.details["pages_checked"] == 2
    assert result.details["contact_page_url"] == "https://cafe.example/contact"
    assert any(item["url"].endswith("/menu") and not item["ok"] for item in result.details["checked_links"])
    # External links are never fetched and no form is ever submitted.
    assert not any("calendly.com" in line or "doordash.com" in line for line in log)
    assert all(method in {"GET", "HEAD"} for method, _url in (line.split(" ", 1) for line in log))


def test_checker_respects_robots_disallow_without_fetching_site():
    log: list[str] = []
    routes = {
        "https://blocked.example/robots.txt": httpx.Response(
            200,
            text="User-agent: *\nDisallow: /\n",
            headers={"content-type": "text/plain"},
        ),
        "https://blocked.example/": html_response(HOME_HTML),
    }
    checker = WebsiteChecker(inspection_settings(), transport=make_transport(routes, log))
    try:
        result = checker.inspect("https://blocked.example/")
    finally:
        checker.close()

    assert result.status == INSPECTION_BLOCKED
    assert "https://blocked.example/" not in [line.split(" ", 1)[1] for line in log]


def test_checker_reports_http_error_and_transport_failure():
    error_routes = {"https://down.example/": httpx.Response(503, text="unavailable")}
    checker = WebsiteChecker(inspection_settings(), transport=make_transport(error_routes))
    try:
        result = checker.inspect("https://down.example/")
    finally:
        checker.close()
    assert result.status == INSPECTION_ERROR
    assert result.http_status == 503

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    failing = {
        "https://offline.example/": boom,
        "https://offline.example/robots.txt": httpx.Response(404),
    }
    checker = WebsiteChecker(inspection_settings(), transport=make_transport(failing))
    try:
        result = checker.inspect("https://offline.example/")
    finally:
        checker.close()
    assert result.status == INSPECTION_ERROR
    assert "ConnectError" in result.details["error"]


def test_checker_rejects_invalid_urls_and_non_html_pages():
    checker = WebsiteChecker(inspection_settings(), transport=make_transport({}))
    try:
        assert checker.inspect("").status == INSPECTION_INVALID
        assert checker.inspect("ftp://example.com/file").status == INSPECTION_INVALID
    finally:
        checker.close()

    routes = {
        "https://files.example/": httpx.Response(
            200, content=b"%PDF-1.4", headers={"content-type": "application/pdf"}
        )
    }
    checker = WebsiteChecker(inspection_settings(), transport=make_transport(routes))
    try:
        result = checker.inspect("https://files.example/")
    finally:
        checker.close()
    assert result.status == INSPECTION_ERROR
    assert "HTML" in result.details["error"]


# ---------------------------------------------------------------------- service
def test_service_persists_results_and_skips_fresh_sites(session):
    business = add_business(session, "Cafe One", "https://one.example/")
    checker = StubChecker()
    service = WebsiteInspectionService(checker, inspection_settings(max_sites_per_run=5))

    first = service.run(session)
    assert first.sites_selected == 1
    assert first.sites_inspected == 1 and first.sites_ok == 1

    stored = session.scalars(select(WebsiteInspection)).all()
    assert len(stored) == 1
    row = stored[0]
    assert row.business_id == business.id
    assert row.status == INSPECTION_OK
    assert row.mobile_indicators is True
    assert row.broken_links == 0
    assert json.loads(row.inspection_details)["final_url"] == "https://one.example/"
    assert latest_inspection_for(session, business.id) is not None

    second = service.run(session)
    assert second.sites_selected == 0
    assert checker.calls == ["https://one.example/"]
    service.close()
    assert checker.closed is True


def test_selection_respects_revisit_and_retry_windows(session):
    now = utcnow()
    fresh_ok = add_business(session, "Fresh OK", "https://fresh.example/")
    stale_ok = add_business(session, "Stale OK", "https://stale.example/")
    recent_fail = add_business(session, "Recent Fail", "https://fail.example/")
    old_fail = add_business(session, "Old Fail", "https://old.example/")
    add_business(session, "Never Inspected", "https://never.example/")
    add_business(session, "No Website")
    session.add_all(
        [
            WebsiteInspection(
                business_id=fresh_ok.id,
                status=INSPECTION_OK,
                inspected_at=now - timedelta(days=1),
            ),
            WebsiteInspection(
                business_id=stale_ok.id,
                status=INSPECTION_OK,
                inspected_at=now - timedelta(days=40),
            ),
            WebsiteInspection(
                business_id=recent_fail.id,
                status=INSPECTION_ERROR,
                inspected_at=now - timedelta(hours=2),
            ),
            WebsiteInspection(
                business_id=old_fail.id,
                status=INSPECTION_ERROR,
                inspected_at=now - timedelta(days=3),
            ),
        ]
    )
    session.commit()

    service = WebsiteInspectionService(StubChecker(), inspection_settings(max_sites_per_run=10))
    names = {business.name for business in service.select_targets(session, now=now)}
    assert names == {"Stale OK", "Old Fail", "Never Inspected"}

    forced = {business.name for business in service.select_targets(session, force=True, now=now)}
    assert {"Fresh OK", "Recent Fail"} <= forced
    assert "No Website" not in forced


def test_batch_limit_stats_and_failure_recording(session):
    for index in range(3):
        add_business(session, f"Site {index}", f"https://site{index}.example/")

    results = {
        "https://site0.example/": InspectionResult(
            url="https://site0.example/",
            status=INSPECTION_ERROR,
            details={"error": "HTTP 503"},
        )
    }
    checker = StubChecker(results)
    service = WebsiteInspectionService(checker, inspection_settings(max_sites_per_run=2))
    result = service.run(session)

    assert result.sites_selected == 2
    assert result.sites_inspected == 2
    assert result.sites_failed == 1
    assert result.sites_ok == 1

    stats = inspection_stats(session)
    assert stats["with_website"] == 3
    assert stats["inspected"] == 2
    assert stats["never_inspected"] == 1
    assert stats["ok"] == 1
    assert stats["failed"] == 1
    assert len(session.scalars(select(WebsiteInspection)).all()) == 2


def test_service_stores_findings_from_real_checker(session):
    business = add_business(session, "Real Site", "https://cafe.example/")
    routes = {
        "https://cafe.example/robots.txt": httpx.Response(
            200, text="User-agent: *\nAllow: /\n", headers={"content-type": "text/plain"}
        ),
        "https://cafe.example/": html_response(HOME_HTML),
        "https://cafe.example/contact": html_response(CONTACT_HTML),
        "https://cafe.example/about": html_response("<html><body>About</body></html>"),
        "https://cafe.example/shop": html_response("<html><body>Shop</body></html>"),
        "https://cafe.example/menu": httpx.Response(404),
    }
    service = WebsiteInspectionService(
        WebsiteChecker(inspection_settings(), transport=make_transport(routes)),
        inspection_settings(),
    )
    try:
        result = service.run(session)
    finally:
        service.close()

    assert result.sites_ok == 1
    row = latest_inspection_for(session, business.id)
    assert row is not None
    assert row.status == INSPECTION_OK
    assert row.https_enabled is True
    assert row.mobile_indicators is True
    assert row.contact_page_found is True
    assert row.booking_found is True
    assert row.ordering_found is True
    assert row.ecommerce_found is True
    assert row.broken_links == 1
    details = json.loads(row.inspection_details)
    assert details["robots_policy"] == "file"
    assert len(details["checked_links"]) == 3


# --------------------------------------------------------------------- settings
def test_settings_accept_legacy_payload_without_inspection_section():
    legacy = json.dumps(
        {"version": 1, "discovery": {"countries": ["DE"], "categories": ["cafes"]}}
    )
    settings = AppSettings.model_validate_json(legacy)
    assert settings.inspection.respect_robots_txt is True
    assert settings.inspection.max_pages_per_site == 2
    assert settings.inspection.user_agent.startswith("StudioAgent/")


def test_inspection_settings_validate_bounds():
    with pytest.raises(ValidationError):
        InspectionSettings(request_timeout_seconds=1)
    with pytest.raises(ValidationError):
        InspectionSettings(max_links_to_check=99)
    with pytest.raises(ValidationError):
        InspectionSettings(user_agent="   ")
