"""OpenStreetMap discovery via the public Overpass API.

Only public OpenStreetMap data is queried, using the documented Overpass API
endpoint with a descriptive User-Agent, a request rate limit, bounded result
sizes and retries with exponential backoff. Nothing is scraped from websites
whose terms forbid it.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any, Optional

import httpx

from config.categories import CATEGORIES
from config.settings import DiscoverySettings
from leads.contacts import clean_email, facebook_page, instagram_handle
from discovery.sources.base import (
    DiscoverySource,
    FetchResult,
    JobSpec,
    RawBusiness,
    SourceError,
    Subdivision,
)

logger = logging.getLogger(__name__)

USER_AGENT = "StudioAgent/0.1 (local business discovery research tool)"
# OpenStreetMap tags that hold an email address, and the tags that mean the
# business already has a website. A target loop asks for the first and excludes
# the second, so every answer holds leads it can email.
EMAIL_TAGS: tuple[str, ...] = ("email", "contact:email")
NO_WEBSITE_FILTERS: tuple[str, ...] = (
    '[!"website"]',
    '[!"contact:website"]',
    '[!"url"]',
    '[!"contact:url"]',
)
# Tags that hold a website. The plain three are the common ones; the same key
# with a language suffix ("website:de") is just as real a website.
WEBSITE_TAGS: tuple[str, ...] = ("website", "contact:website", "url", "contact:url")
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
# A "round" is one pass over every configured endpoint. Overpass answers 502
# while its worker queue is full, so the next instance is tried immediately and
# the whole list is retried again after a real backoff.
MAX_ROUNDS = 2
BACKOFF_BASE_SECONDS = 3.0
MAX_BACKOFF_SECONDS = 30.0
# One slow or overloaded server must not eat a whole search window: each
# attempt is capped, and the query as a whole gives up after this long.
MAX_ATTEMPT_TIMEOUT_SECONDS = 45.0
MAX_QUERY_SECONDS = 90.0
# An endpoint that just failed is skipped for this long by the same source.
# This source serves one discovery cycle (many searches), so a mirror that
# answered once is tried first and a dead one stops costing a timeout each
# search. The next cycle starts with a clean order again.
ENDPOINT_COOLDOWN_SECONDS = 600.0


class RateLimiter:
    """Process-wide minimum interval between outgoing requests."""

    def __init__(self, min_interval_seconds: float) -> None:
        self._min_interval = max(0.0, float(min_interval_seconds))
        self._lock = threading.Lock()
        self._last_request = 0.0

    def wait(self, sleep=time.sleep) -> None:
        if self._min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            remaining = self._min_interval - (now - self._last_request)
            if remaining > 0:
                sleep(remaining)
            self._last_request = time.monotonic()


class OpenStreetMapSource(DiscoverySource):
    name = "openstreetmap"

    def __init__(
        self,
        settings: DiscoverySettings,
        client: Optional[httpx.Client] = None,
        sleep=time.sleep,
    ) -> None:
        self._settings = settings
        self._sleep = sleep
        self._endpoints = settings.effective_overpass_endpoints
        self._rate_limiter = RateLimiter(settings.min_seconds_between_requests)
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(settings.request_timeout_seconds),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
        )
        self._owns_client = client is None
        self._failed_until: dict[str, float] = {}
        self._last_success: dict[str, float] = {}

    @property
    def endpoints(self) -> list[str]:
        """The endpoints this source will try, in order."""
        return list(self._endpoints)

    def _ordered_endpoints(self) -> list[str]:
        """Healthy endpoints first: the newest success, then the untried ones.

        Dead endpoints go last, so a search does not wait on them while a
        working mirror is available.
        """
        now = time.monotonic()
        healthy = [
            endpoint
            for endpoint in self._endpoints
            if self._failed_until.get(endpoint, 0.0) <= now
        ]
        cooling = [endpoint for endpoint in self._endpoints if endpoint not in healthy]
        healthy.sort(key=lambda endpoint: -self._last_success.get(endpoint, 0.0))
        return healthy + cooling

    def _mark_failed(self, endpoint: str) -> None:
        self._failed_until[endpoint] = time.monotonic() + ENDPOINT_COOLDOWN_SECONDS

    def _mark_ok(self, endpoint: str) -> None:
        self._last_success[endpoint] = time.monotonic()
        self._failed_until.pop(endpoint, None)

    # ---------------------------------------------------------------- requests
    def _post_query(self, query: str) -> dict[str, Any]:
        """Run one Overpass query, failing over between public instances.

        The public servers are frequently "at capacity" and answer 502 with an
        explicit instruction to retry with exponential backoff. Failing over to
        the next instance turns that into a normal request instead of a failed
        search job, and the backoff between rounds gives the servers time to
        drain their queue.
        """
        last_error: Optional[Exception] = None
        attempt_timeout = min(
            MAX_ATTEMPT_TIMEOUT_SECONDS, float(self._settings.request_timeout_seconds)
        )
        deadline = time.monotonic() + min(
            float(self._settings.request_timeout_seconds), MAX_QUERY_SECONDS
        )
        for round_index in range(MAX_ROUNDS):
            if time.monotonic() >= deadline:
                break
            for endpoint in self._ordered_endpoints():
                if time.monotonic() >= deadline:
                    break
                self._rate_limiter.wait(sleep=self._sleep)
                host = _host(endpoint)
                try:
                    response = self._client.post(
                        endpoint, data={"data": query}, timeout=attempt_timeout
                    )
                except httpx.RequestError as exc:
                    last_error = exc
                    self._mark_failed(endpoint)
                    logger.warning("Overpass request to %s failed: %s", host, exc)
                    continue

                if response.status_code in RETRYABLE_STATUS_CODES:
                    last_error = SourceError(
                        f"{host} is unavailable (HTTP {response.status_code})"
                    )
                    self._mark_failed(endpoint)
                    logger.warning(
                        "Overpass %s is busy (HTTP %s); trying the next endpoint",
                        host,
                        response.status_code,
                    )
                    retry_after = _retry_after_seconds(response)
                    if retry_after:
                        self._sleep(min(retry_after, MAX_BACKOFF_SECONDS))
                    continue

                if response.status_code != 200:
                    self._mark_failed(endpoint)
                    raise SourceError(
                        f"Overpass request failed with HTTP {response.status_code}"
                    )

                try:
                    payload = response.json()
                except ValueError:
                    # Some mirrors answer with an HTML/XML error page and a 200.
                    last_error = SourceError(f"{host} returned a non-JSON response")
                    self._mark_failed(endpoint)
                    logger.warning(
                        "Overpass %s returned a non-JSON response; trying the next endpoint",
                        host,
                    )
                    continue

                remark = payload.get("remark")
                if remark:
                    # Overpass reports timeouts / memory exhaustion in "remark";
                    # another instance may still be able to answer.
                    last_error = SourceError(f"Overpass reported a problem: {remark}")
                    self._mark_failed(endpoint)
                    logger.warning("Overpass %s reported: %s", host, remark)
                    continue

                self._mark_ok(endpoint)
                return payload

            if round_index + 1 < MAX_ROUNDS:
                self._backoff(round_index)

        raise SourceError(
            "Overpass request failed on every endpoint after "
            f"{MAX_ROUNDS} attempt(s): {last_error}"
        )

    def _backoff(self, attempt: int) -> None:
        delay = min(
            MAX_BACKOFF_SECONDS,
            BACKOFF_BASE_SECONDS * (2 ** attempt) + random.uniform(0, 0.5),
        )
        self._sleep(delay)

    # ----------------------------------------------------------------- queries
    def build_business_query(
        self, job: JobSpec, limit: int, contactable_only: bool = False
    ) -> str:
        category = CATEGORIES.get(job.category)
        if category is None:
            raise SourceError(f"Unsupported discovery category: {job.category!r}")
        lines: list[str] = []
        for key, value in category.osm_filters:
            base = f'nwr["{key}"="{value}"]["name"]'
            if not contactable_only:
                lines.append(f"{base}(area.searchArea);")
                continue
            # A business the loop can email has an email address and no
            # website. Asking Overpass for that cuts hundreds of unusable
            # records from every answer.
            no_website = "".join(NO_WEBSITE_FILTERS)
            for email_key in EMAIL_TAGS:
                lines.append(
                    f'{base}["{email_key}"]{no_website}(area.searchArea);'
                )
        filters = "\n  ".join(lines)
        return (
            "[out:json][timeout:{timeout}];\n"
            'area["{field}"="{code}"]->.searchArea;\n'
            "(\n  {filters}\n);\n"
            "out body center {limit};\n"
        ).format(
            timeout=self._settings.request_timeout_seconds,
            field=job.area_field,
            code=job.area_code,
            filters=filters,
            limit=int(limit),
        )

    def build_subdivision_query(self, country: str) -> str:
        return (
            "[out:json][timeout:{timeout}];\n"
            'area["ISO3166-1"="{country}"][admin_level=2]->.countryArea;\n'
            'rel(area.countryArea)["boundary"="administrative"]["admin_level"="4"]'
            '["ISO3166-2"];\n'
            "out tags 200;\n"
        ).format(timeout=min(self._settings.request_timeout_seconds, 120), country=country)

    # ------------------------------------------------------------------ public
    def fetch_businesses(
        self, job: JobSpec, contactable_only: bool = False
    ) -> FetchResult:
        query = self.build_business_query(
            job, self._settings.result_limit_per_job, contactable_only=contactable_only
        )
        payload = self._post_query(query)
        elements = payload.get("elements")
        if not isinstance(elements, list):
            raise SourceError("Overpass response did not contain an elements list")

        result = FetchResult()
        for element in elements:
            raw = self._parse_element(element, job)
            if raw is None:
                result.skipped += 1
                continue
            result.businesses.append(raw)

        logger.info(
            "OpenStreetMap %s/%s: %s businesses (%s skipped)",
            job.region_key,
            job.category,
            len(result.businesses),
            result.skipped,
        )
        return result

    def fetch_subdivisions(self, country: str) -> list[Subdivision]:
        payload = self._post_query(self.build_subdivision_query(country))
        subdivisions: list[Subdivision] = []
        seen: set[str] = set()

        for element in payload.get("elements", []):
            tags = element.get("tags") or {}
            code = str(tags.get("ISO3166-2", "")).strip().upper()
            if not code or not code.startswith(country.upper()) or code in seen:
                continue
            seen.add(code)
            subdivisions.append(
                Subdivision(code=code, name=tags.get("name"), level="ISO3166-2")
            )

        if not subdivisions:
            logger.info(
                "No ISO3166-2 subdivisions found for %s; using country-level area", country
            )
            return [Subdivision(code=country.upper(), name=None, level="ISO3166-1")]

        # Keep plans bounded: large countries still get many useful areas.
        return subdivisions[:60]

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # ----------------------------------------------------------------- parsing
    def _parse_element(self, element: Any, job: JobSpec) -> Optional[RawBusiness]:
        if not isinstance(element, dict):
            return None
        element_type = element.get("type")
        element_id = element.get("id")
        if not element_type or element_id is None:
            return None

        tags = element.get("tags") or {}
        if not isinstance(tags, dict):
            return None

        name = _first(tags, "name", "brand", "operator")
        if not name:
            # Unnamed map features are not businesses we can act on.
            return None

        center = element.get("center") or {}
        latitude = element.get("lat", center.get("lat") if isinstance(center, dict) else None)
        longitude = element.get("lon", center.get("lon") if isinstance(center, dict) else None)

        try:
            return RawBusiness(
                name=name,
                category=job.category,
                country=job.country.upper(),
                city=_first(tags, "addr:city", "addr:town", "addr:village"),
                address=_build_address(tags),
                phone=_first(tags, "phone", "contact:phone", "contact:mobile"),
                website=_website(tags),
                email=clean_email(_first(tags, "email", "contact:email")),
                instagram=instagram_handle(
                    _first(tags, "contact:instagram", "instagram")
                ),
                facebook=facebook_page(
                    _first(tags, "contact:facebook", "facebook")
                ),
                latitude=float(latitude) if latitude is not None else None,
                longitude=float(longitude) if longitude is not None else None,
                source=self.name,
                source_id=f"{element_type}/{element_id}",
                extra={k: v for k, v in tags.items() if k.startswith(("addr:", "contact:"))},
            )
        except (TypeError, ValueError) as exc:
            logger.warning("Skipping malformed OpenStreetMap element %s: %s", element_id, exc)
            return None


def _host(endpoint: str) -> str:
    """Readable host name for logs (never the full query URL)."""
    return endpoint.split("//", 1)[-1].split("/", 1)[0]


def _retry_after_seconds(response: httpx.Response) -> float:
    """Seconds an endpoint asked us to wait, when it says so."""
    value = response.headers.get("retry-after")
    if not value:
        return 0.0
    try:
        return max(0.0, float(value))
    except ValueError:
        return 0.0


def _first(tags: dict[str, Any], *keys: str) -> Optional[str]:
    for key in keys:
        value = tags.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _website(tags: dict[str, Any]) -> Optional[str]:
    """The website tag, including a language or role variant such as website:de."""
    direct = _first(tags, *WEBSITE_TAGS)
    if direct:
        return direct
    for key, value in tags.items():
        if not isinstance(value, str) or not value.strip():
            continue
        if key.startswith(("website:", "contact:website:")):
            return value.strip()
    return None


def _build_address(tags: dict[str, Any]) -> Optional[str]:
    full = _first(tags, "addr:full")
    if full:
        return full

    street = _first(tags, "addr:street")
    house_number = _first(tags, "addr:housenumber")
    postcode = _first(tags, "addr:postcode")
    city = _first(tags, "addr:city", "addr:town", "addr:village")

    line_one = " ".join(part for part in (street, house_number) if part)
    line_two = " ".join(part for part in (postcode, city) if part)
    address = ", ".join(part for part in (line_one, line_two) if part)
    return address or None
