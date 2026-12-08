"""Inspect one business website and report rule-based findings.

The checker never submits forms, never follows external links for checking and
never sends messages. It fetches the homepage, an optional contact page and a
bounded list of same-site links, honouring robots.txt (including Crawl-delay)
and a per-host delay between requests.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

from config.settings import InspectionSettings
from inspection import feature_detector
from inspection.fetcher import HttpFetcher, PageResponse
from inspection.robots import RobotsPolicy, RobotsRule, parse_robots, robots_url, site_host
from leads.normalize import clean_website

logger = logging.getLogger(__name__)

INSPECTION_OK = "ok"
INSPECTION_ERROR = "error"
INSPECTION_BLOCKED = "blocked_by_robots"
INSPECTION_INVALID = "invalid_url"

ALL_INSPECTION_STATUSES = (INSPECTION_OK, INSPECTION_ERROR, INSPECTION_BLOCKED, INSPECTION_INVALID)

STATUS_LABELS: dict[str, str] = {
    INSPECTION_OK: "Inspected",
    INSPECTION_ERROR: "Unreachable / error",
    INSPECTION_BLOCKED: "Blocked by robots.txt",
    INSPECTION_INVALID: "Invalid website URL",
}


@dataclass
class InspectionResult:
    """Outcome of inspecting one website, ready to store."""

    url: str
    status: str
    http_status: Optional[int] = None
    https_enabled: Optional[bool] = None
    mobile_indicators: Optional[bool] = None
    contact_page_found: Optional[bool] = None
    booking_found: Optional[bool] = None
    ordering_found: Optional[bool] = None
    ecommerce_found: Optional[bool] = None
    broken_links: Optional[int] = None
    email: Optional[str] = None
    instagram: Optional[str] = None
    facebook: Optional[str] = None
    details: dict[str, Any] = field(default_factory=dict)

    def details_json(self) -> str:
        return json.dumps(self.details, ensure_ascii=False, sort_keys=True, default=str)


class WebsiteChecker:
    """Stateless-ish checker: one instance can inspect many sites in parallel."""

    def __init__(
        self,
        settings: InspectionSettings,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.settings = settings
        self.fetcher = HttpFetcher(
            user_agent=settings.user_agent,
            timeout_seconds=settings.request_timeout_seconds,
            min_seconds_between_requests=settings.min_seconds_between_requests,
            transport=transport,
        )
        self._robots_cache: dict[str, RobotsPolicy] = {}
        self._robots_lock = threading.Lock()

    def close(self) -> None:
        self.fetcher.close()

    def __enter__(self) -> "WebsiteChecker":
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------- public API
    def inspect(self, website: str) -> InspectionResult:
        url = clean_website(website) or ""
        parsed = urlparse(url)
        if not url or parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return InspectionResult(
                url=url or (website or ""),
                status=INSPECTION_INVALID,
                details={"error": "Not a valid http(s) website URL"},
            )
        https = parsed.scheme == "https"
        try:
            return self._inspect(url, parsed)
        except Exception as exc:  # noqa: BLE001 - one site must never break a batch
            logger.exception("Unexpected failure inspecting %s", url)
            return InspectionResult(
                url=url,
                status=INSPECTION_ERROR,
                https_enabled=https,
                details={"error": f"{type(exc).__name__}: {exc}"},
            )

    # ---------------------------------------------------------------- helpers
    def _robots_policy(self, url: str) -> RobotsPolicy:
        if not self.settings.respect_robots_txt:
            return RobotsPolicy(source="ignored")

        host = site_host(url)
        with self._robots_lock:
            cached = self._robots_cache.get(host)
        if cached is not None:
            return cached

        target = robots_url(url)
        response = self.fetcher.get(target)
        if response.error is not None:
            policy = RobotsPolicy(source="error")
            logger.info("robots.txt for %s unreachable (%s); assuming allowed", host, response.error)
        elif response.status_code in (401, 403):
            policy = RobotsPolicy(source="file")
            policy.rules.append(RobotsRule.build("/", allow=False))
        elif response.status_code >= 400:
            policy = RobotsPolicy(source="missing")
        elif response.is_html:
            # A soft-404 HTML page is not a robots file.
            policy = RobotsPolicy(source="missing")
        else:
            policy = parse_robots(response.text, user_agent=self.settings.user_agent)
            policy.source = "file"

        with self._robots_lock:
            self._robots_cache[host] = policy
        return policy

    def _inspect(self, url: str, parsed: Any) -> InspectionResult:
        policy = self._robots_policy(url)
        details: dict[str, Any] = {
            "robots_policy": policy.source,
            "robots_url": robots_url(url),
        }
        if policy.crawl_delay:
            details["crawl_delay"] = policy.crawl_delay
            self.fetcher.limiter.set_min_seconds(parsed.hostname or "", policy.crawl_delay)

        path = parsed.path or "/"
        if not policy.allows(path):
            details["error"] = "robots.txt disallows this page"
            details["disallowed_path"] = path
            return InspectionResult(
                url=url,
                status=INSPECTION_BLOCKED,
                https_enabled=parsed.scheme == "https",
                details=details,
            )

        homepage = self.fetcher.get(url)
        details["final_url"] = homepage.final_url
        details["http_status"] = homepage.status_code
        details["elapsed_ms"] = homepage.elapsed_ms
        if homepage.truncated:
            details["body_truncated"] = True

        if homepage.error is not None:
            details["error"] = homepage.error
            return InspectionResult(
                url=url,
                status=INSPECTION_ERROR,
                https_enabled=parsed.scheme == "https",
                details=details,
            )
        if not homepage.ok:
            details["error"] = f"HTTP {homepage.status_code}"
            return InspectionResult(
                url=url,
                status=INSPECTION_ERROR,
                http_status=homepage.status_code,
                https_enabled=parsed.scheme == "https",
                details=details,
            )
        if not homepage.is_html:
            details["error"] = f"Not an HTML page ({homepage.content_type or 'unknown type'})"
            return InspectionResult(
                url=url,
                status=INSPECTION_ERROR,
                http_status=homepage.status_code,
                https_enabled=parsed.scheme == "https",
                details=details,
            )

        https_enabled = urlparse(homepage.final_url).scheme == "https"
        features = feature_detector.analyse_page(homepage.text, homepage.final_url)
        details["page_title"] = features.title
        pages_checked = 1

        contact_url = features.contact_page_url
        details["contact_page_url"] = contact_url
        if contact_url:
            contact = self._fetch_extra_page(contact_url, policy, details)
            if contact is not None:
                pages_checked += 1
                features = feature_detector.merge_features(
                    features,
                    feature_detector.analyse_page(contact.text, contact.final_url),
                )

        details["pages_checked"] = pages_checked
        details["contact_details"] = {
            "email": features.email,
            "instagram": features.instagram,
            "facebook": features.facebook,
        }
        details["booking_evidence"] = features.booking_evidence
        details["ordering_evidence"] = features.ordering_evidence
        details["ecommerce_evidence"] = features.ecommerce_evidence

        if self.settings.max_links_to_check > 0:
            broken, checked = self._check_links(homepage, features, contact_url, policy, url)
        else:
            broken, checked = 0, []
        details["broken_links"] = broken
        details["checked_links"] = checked

        return InspectionResult(
            url=url,
            status=INSPECTION_OK,
            http_status=homepage.status_code,
            https_enabled=https_enabled,
            mobile_indicators=features.mobile_indicators,
            contact_page_found=bool(contact_url),
            booking_found=bool(features.booking_evidence),
            ordering_found=bool(features.ordering_evidence),
            ecommerce_found=bool(features.ecommerce_evidence),
            broken_links=broken,
            email=features.email,
            instagram=features.instagram,
            facebook=features.facebook,
            details=details,
        )

    def _fetch_extra_page(
        self, url: str, policy: RobotsPolicy, details: dict[str, Any]
    ) -> Optional[PageResponse]:
        """Fetch a secondary page (contact) if robots allows it."""
        path = urlparse(url).path or "/"
        if not policy.allows(path):
            details["contact_page_status"] = "disallowed by robots.txt"
            return None
        response = self.fetcher.get(url)
        details["contact_page_status"] = response.error or response.status_code
        if response.ok and response.is_html:
            return response
        return None

    def _check_links(
        self,
        homepage: PageResponse,
        features: feature_detector.PageFeatures,
        contact_url: Optional[str],
        policy: RobotsPolicy,
        site_url: str,
    ) -> tuple[int, list[dict[str, Any]]]:
        """HEAD (then GET) a bounded list of internal links to find broken ones."""
        already_fetched = {homepage.requested_url, homepage.final_url}
        if contact_url:
            already_fetched.add(contact_url)

        candidates: list[str] = []
        for link in features.links:
            if len(candidates) >= self.settings.max_links_to_check:
                break
            if link.url in already_fetched or link.url in candidates:
                continue
            if not feature_detector.is_same_site(link.url, site_url):
                continue
            if not policy.allows(link.path or "/"):
                continue
            candidates.append(link.url)

        broken = 0
        checked: list[dict[str, Any]] = []
        for link_url in candidates:
            response = self.fetcher.get(link_url, method="HEAD")
            if response.status_code in (405, 501) or response.error is not None:
                # Some servers reject HEAD: confirm with a real GET.
                response = self.fetcher.get(link_url)
            is_ok = response.error is None and response.status_code < 400
            if not is_ok:
                broken += 1
            checked.append(
                {
                    "url": link_url,
                    "status": response.status_code if response.error is None else None,
                    "error": response.error,
                    "ok": is_ok,
                }
            )
        return broken, checked
