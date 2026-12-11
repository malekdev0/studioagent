"""OpenStreetMap/Overpass adapter tests using mocked HTTP responses."""

from __future__ import annotations

import json

import httpx
import pytest

from discovery.sources.base import JobSpec, SourceError
from discovery.sources.openstreetmap import OpenStreetMapSource


def _job(category: str = "cafes") -> JobSpec:
    return JobSpec(
        id=1,
        source="openstreetmap",
        country="DE",
        region_key="DE-BE",
        region_name="Berlin",
        area_field="ISO3166-2",
        area_code="DE-BE",
        category=category,
    )


def _source(handler, settings) -> OpenStreetMapSource:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenStreetMapSource(settings, client=client, sleep=lambda _seconds: None)


def _payload(elements) -> httpx.Response:
    return httpx.Response(200, content=json.dumps({"elements": elements}))


def test_fetch_businesses_parses_public_fields(settings):
    elements = [
        {
            "type": "node",
            "id": 101,
            "lat": 52.531,
            "lon": 13.384,
            "tags": {
                "name": "Café Mitte",
                "amenity": "cafe",
                "addr:street": "Torstraße",
                "addr:housenumber": "5",
                "addr:postcode": "10119",
                "addr:city": "Berlin",
                "phone": "+49 30 123456",
                "website": "www.cafe-mitte.de",
            },
        },
        {
            "type": "way",
            "id": 202,
            "center": {"lat": 48.137, "lon": 11.575},
            "tags": {"name": "Cafe Süd", "shop": "cafe"},
        },
        {
            "type": "node",
            "id": 303,
            "lat": 1.0,
            "lon": 2.0,
            "tags": {"amenity": "cafe"},
        },
    ]

    source = _source(lambda request: _payload(elements), settings)
    result = source.fetch_businesses(_job())

    assert len(result.businesses) == 2
    assert result.skipped == 1

    first = result.businesses[0]
    assert first.name == "Café Mitte"
    assert first.category == "cafes"
    assert first.country == "DE"
    assert first.city == "Berlin"
    assert first.address == "Torstraße 5, 10119 Berlin"
    assert first.phone == "+49 30 123456"
    assert first.website == "www.cafe-mitte.de"
    assert first.latitude == pytest.approx(52.531)
    assert first.source_id == "node/101"

    second = result.businesses[1]
    assert second.city is None
    assert second.address is None
    assert second.phone is None
    assert second.website is None
    assert second.latitude == pytest.approx(48.137)
    assert second.source_id == "way/202"


def test_a_language_suffixed_website_tag_counts_as_a_website(settings):
    elements = [
        {
            "type": "node",
            "id": 404,
            "lat": 52.53,
            "lon": 13.38,
            "tags": {
                "name": "Praxis Dr. Leu",
                "amenity": "doctors",
                "email": "info@dr-leu.de",
                "website:de": "http://www.dr-leu.de/",
            },
        },
        {
            "type": "node",
            "id": 405,
            "lat": 52.53,
            "lon": 13.38,
            "tags": {
                "name": "Kinderarzt Trebuth",
                "amenity": "doctors",
                "contact:email": "info@kinderarztpraxis-trebuth.de",
                "contact:website:de": "http://www.kinderarztpraxis-trebuth.de",
            },
        },
    ]

    source = _source(lambda request: _payload(elements), settings)
    result = source.fetch_businesses(_job("doctors"))

    assert result.businesses[0].website == "http://www.dr-leu.de/"
    assert result.businesses[1].website == "http://www.kinderarztpraxis-trebuth.de"


def test_query_contains_area_and_category_filters(settings):
    source = _source(lambda request: _payload([]), settings)

    query = source.build_business_query(_job("restaurants"), limit=25)

    assert 'area["ISO3166-2"="DE-BE"]->.searchArea;' in query
    assert 'nwr["amenity"="restaurant"]["name"](area.searchArea);' in query
    assert "out body center 25;" in query


def test_contactable_query_asks_for_an_email_and_no_website(settings):
    source = _source(lambda request: _payload([]), settings)

    query = source.build_business_query(
        _job("restaurants"), limit=25, contactable_only=True
    )

    assert '["email"]' in query
    assert '["contact:email"]' in query
    assert '[!"website"]' in query
    assert '[!"contact:website"]' in query
    assert '[!"url"]' in query
    assert "out body center 25;" in query


def test_a_mirror_that_worked_is_tried_first_and_a_dead_one_is_skipped(settings):
    calls: list[str] = []

    def handler(request):
        calls.append(str(request.url))
        if "overpass-api.de" in str(request.url):
            return httpx.Response(502, text="busy")
        return _payload([])

    source = _source(handler, settings)
    source._post_query("[out:json];")
    first_round = list(calls)

    calls.clear()
    source._post_query("[out:json];")

    assert any("overpass-api.de" in url for url in first_round)
    assert calls[0] != first_round[0]
    assert not any("overpass-api.de" in url for url in calls)


def test_unknown_category_is_rejected(settings):
    source = _source(lambda request: _payload([]), settings)
    job = JobSpec(
        id=1,
        source="openstreetmap",
        country="DE",
        region_key="DE-BE",
        region_name="Berlin",
        area_field="ISO3166-2",
        area_code="DE-BE",
        category="not_a_category",
    )

    with pytest.raises(SourceError):
        source.fetch_businesses(job)


def test_rate_limited_response_is_retried(settings):
    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, text="too many requests")
        return _payload([])

    source = _source(handler, settings)
    result = source.fetch_businesses(_job())

    assert calls["count"] == 2
    assert result.businesses == []


def test_server_errors_eventually_raise(settings):
    calls = {"count": 0, "hosts": set()}

    def handler(request):
        calls["count"] += 1
        calls["hosts"].add(request.url.host)
        return httpx.Response(503, text="unavailable")

    source = _source(handler, settings)

    with pytest.raises(SourceError):
        source.fetch_businesses(_job())
    # Every configured endpoint is tried, and the whole list is retried.
    assert calls["count"] == len(source.endpoints) * 2
    assert calls["hosts"] == {endpoint.split("//", 1)[1].split("/", 1)[0] for endpoint in source.endpoints}


def test_busy_endpoint_fails_over_to_the_next(settings):
    calls = {"count": 0, "hosts": []}

    def handler(request):
        calls["count"] += 1
        calls["hosts"].append(request.url.host)
        if calls["count"] == 1:
            # overpass-api.de answers exactly this when its queue is full.
            return httpx.Response(502, text="at capacity")
        return _payload(
            [
                {
                    "type": "node",
                    "id": 7,
                    "lat": 52.5,
                    "lon": 13.4,
                    "tags": {"name": "Cafe Failover", "amenity": "cafe"},
                }
            ]
        )

    source = _source(handler, settings)
    result = source.fetch_businesses(_job())

    assert calls["count"] == 2
    assert calls["hosts"][0] != calls["hosts"][1]
    assert [business.name for business in result.businesses] == ["Cafe Failover"]


def test_non_json_mirror_error_fails_over(settings):
    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(200, text="<html>osm3s error</html>")
        return _payload([])

    source = _source(handler, settings)
    result = source.fetch_businesses(_job())

    assert calls["count"] == 2
    assert result.businesses == []


def test_overpass_remark_is_treated_as_failure(settings):
    def handler(request):
        return httpx.Response(
            200,
            content=json.dumps(
                {"remark": "runtime error: Query timed out", "elements": []}
            ),
        )

    source = _source(handler, settings)

    with pytest.raises(SourceError):
        source.fetch_businesses(_job())


def test_non_json_response_raises(settings):
    source = _source(lambda request: httpx.Response(200, text="<html>oops</html>"), settings)

    with pytest.raises(SourceError):
        source.fetch_businesses(_job())


def test_network_errors_are_retried(settings):
    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        if calls["count"] == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return _payload([])

    source = _source(handler, settings)
    source.fetch_businesses(_job())

    assert calls["count"] == 2


def test_subdivisions_are_parsed(settings):
    elements = [
        {
            "type": "relation",
            "id": 62422,
            "tags": {"ISO3166-2": "DE-BE", "name": "Berlin", "admin_level": "4"},
        },
        {
            "type": "relation",
            "id": 2145268,
            "tags": {"ISO3166-2": "DE-BY", "name": "Bayern", "admin_level": "4"},
        },
        {
            "type": "relation",
            "id": 1,
            "tags": {"name": "No code"},
        },
    ]
    source = _source(lambda request: _payload(elements), settings)

    subdivisions = source.fetch_subdivisions("DE")

    assert [subdivision.code for subdivision in subdivisions] == ["DE-BE", "DE-BY"]
    assert subdivisions[0].level == "ISO3166-2"
    assert subdivisions[0].name == "Berlin"


def test_missing_subdivisions_fall_back_to_country_area(settings):
    source = _source(lambda request: _payload([]), settings)

    subdivisions = source.fetch_subdivisions("DE")

    assert len(subdivisions) == 1
    assert subdivisions[0].code == "DE"
    assert subdivisions[0].level == "ISO3166-1"
