"""HTTP fetching for website inspection.

Design notes:

* One ``httpx.Client`` is shared by all threads; httpx clients are thread-safe.
* Every request goes through a per-host rate limiter, so a single site is never
  hit in a burst even when inspections run concurrently.
* Bodies are read with a hard byte cap, so a huge or endless page cannot
  exhaust local memory.
* Transport errors are returned as data (``PageResponse.error``) instead of
  being raised, so one bad site never stops a batch.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 2_000_000
MAX_TEXT_CHARS = 400_000


@dataclass
class PageResponse:
    """The outcome of one HTTP request (success or failure)."""

    requested_url: str
    final_url: str
    status_code: int = 0
    content_type: str = ""
    text: str = ""
    error: Optional[str] = None
    truncated: bool = False
    elapsed_ms: int = 0

    @property
    def ok(self) -> bool:
        return self.error is None and 200 <= self.status_code < 300

    @property
    def is_html(self) -> bool:
        """True when the body looks like an HTML document."""
        if self.error is not None:
            return False
        content_type = (self.content_type or "").lower()
        return not content_type or "html" in content_type or "xml" in content_type


class DomainRateLimiter:
    """Thread-safe minimum delay between requests to the same host."""

    def __init__(self, min_seconds: float = 0.0) -> None:
        self._default = max(0.0, float(min_seconds))
        self._overrides: dict[str, float] = {}
        self._next_at: dict[str, float] = {}
        self._lock = threading.Lock()

    def set_min_seconds(self, host: str, seconds: float) -> None:
        """Raise the delay for one host (used for robots.txt Crawl-delay)."""
        host = host.lower()
        with self._lock:
            current = self._overrides.get(host, self._default)
            self._overrides[host] = max(current, float(seconds))

    def wait(self, url: str) -> None:
        host = (urlparse(url).hostname or "").lower()
        with self._lock:
            delay = max(self._default, self._overrides.get(host, 0.0))
            if delay <= 0:
                return
            now = time.monotonic()
            ready_at = max(now, self._next_at.get(host, 0.0))
            self._next_at[host] = ready_at + delay
            sleep_for = ready_at - now
        if sleep_for > 0:
            time.sleep(sleep_for)


class HttpFetcher:
    """Small GET/HEAD helper with retries, rate limiting and a body cap."""

    def __init__(
        self,
        user_agent: str,
        timeout_seconds: float = 15,
        min_seconds_between_requests: float = 1.0,
        max_attempts: int = 2,
        transport: Optional[httpx.BaseTransport] = None,
        max_bytes: int = MAX_BODY_BYTES,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.max_bytes = max_bytes
        self.limiter = DomainRateLimiter(min_seconds_between_requests)
        self._client = httpx.Client(
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                "Accept-Language": "en;q=0.8,de;q=0.7,fr;q=0.6,es;q=0.5,it;q=0.5",
            },
            follow_redirects=True,
            timeout=httpx.Timeout(float(timeout_seconds)),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HttpFetcher":
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def get(self, url: str, method: str = "GET") -> PageResponse:
        """Fetch a URL, retrying transport errors and 5xx responses once."""
        last: Optional[PageResponse] = None
        for attempt in range(self.max_attempts):
            if attempt:
                time.sleep(0.4 * attempt)
            last = self._request(url, method)
            if last.error is None and last.status_code < 500:
                return last
        assert last is not None
        return last

    # ------------------------------------------------------------- internals
    def _request(self, url: str, method: str) -> PageResponse:
        method = method.upper()
        started = time.monotonic()
        try:
            self.limiter.wait(url)
            with self._client.stream(method, url) as response:
                content_type = response.headers.get("content-type", "")
                body = b""
                truncated = False
                if method != "HEAD":
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes():
                        remaining = self.max_bytes - total
                        if remaining <= 0:
                            truncated = True
                            break
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            total += remaining
                            truncated = True
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                    body = b"".join(chunks)

                text = ""
                if body:
                    encoding = response.encoding or "utf-8"
                    try:
                        text = body.decode(encoding, errors="replace")
                    except LookupError:
                        text = body.decode("utf-8", errors="replace")
                    if len(text) > MAX_TEXT_CHARS:
                        text = text[:MAX_TEXT_CHARS]
                        truncated = True

                return PageResponse(
                    requested_url=url,
                    final_url=str(response.url),
                    status_code=response.status_code,
                    content_type=content_type,
                    text=text,
                    truncated=truncated,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
        except Exception as exc:  # noqa: BLE001 - reported to the caller as data
            return PageResponse(
                requested_url=url,
                final_url=url,
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
