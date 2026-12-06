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
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_RETRIES = 3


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
        self._rate_limiter = RateLimiter(settings.min_seconds_between_requests)
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(settings.request_timeout_seconds),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
        )
        self._owns_client = client is None

    # ---------------------------------------------------------------- requests
    def _post_query(self, query: str) -> dict[str, Any]:
        last_error: Optional[Exception] = None
        for attempt in range(MAX_RETRIES):
            self._rate_limiter.wait(sleep=self._sleep)
            try:
                response = self._client.post(
                    self._settings.overpass_endpoint, data={"data": query}
                )
            except httpx.RequestError as exc:
                last_error = exc
                logger.warning("Overpass request failed (attempt %s): %s", attempt + 1, exc)
                self._backoff(attempt)
                continue

            if response.status_code in RETRYABLE_STATUS_CODES:
                last_error = SourceError(f"Overpass returned HTTP {response.status_code}")
                logger.warning(
                    "Overpass rate limited/unavailable (HTTP %s, attempt %s)",
                    response.status_code,
                    attempt + 1,
                )
                self._backoff(attempt)
                continue

            if response.status_code != 200:
                raise SourceError(
                    f"Overpass request failed with HTTP {response.status_code}"
                )

            try:
                payload = response.json()
            except ValueError as exc:
                raise SourceError("Overpass returned a non-JSON response") from exc

            remark = payload.get("remark")
            if remark:
                # Overpass reports timeouts / memory exhaustion in "remark".
                raise SourceError(f"Overpass reported a problem: {remark}")

            return payload

        raise SourceError(f"Overpass request failed after {MAX_RETRIES} attempts: {last_error}")

    def _backoff(self, attempt: int) -> None:
        delay = min(60.0, (2 ** attempt) + random.uniform(0, 0.5))
        self._sleep(delay)

    # ----------------------------------------------------------------- queries
    def build_business_query(self, job: JobSpec, limit: int) -> str:
        category = CATEGORIES.get(job.category)
        if category is None:
            raise SourceError(f"Unsupported discovery category: {job.category!r}")
        filters = "\n  ".join(
            f'nwr["{key}"="{value}"]["name"](area.searchArea);'
            for key, value in category.osm_filters
        )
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
    def fetch_businesses(self, job: JobSpec) -> FetchResult:
        query = self.build_business_query(job, self._settings.result_limit_per_job)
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
                website=_first(tags, "website", "contact:website", "url"),
                latitude=float(latitude) if latitude is not None else None,
                longitude=float(longitude) if longitude is not None else None,
                source=self.name,
                source_id=f"{element_type}/{element_id}",
                extra={k: v for k, v in tags.items() if k.startswith(("addr:", "contact:"))},
            )
        except (TypeError, ValueError) as exc:
            logger.warning("Skipping malformed OpenStreetMap element %s: %s", element_id, exc)
            return None


def _first(tags: dict[str, Any], *keys: str) -> Optional[str]:
    for key in keys:
        value = tags.get(key)
        if isinstance(value, str) and value.strip():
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
