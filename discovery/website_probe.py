"""Look for a real website when OpenStreetMap has no website tag.

Many businesses never fill in the ``website`` tag in OpenStreetMap, but they
still run a website. The email address often gives it away: a business that
writes to ``info@example.de`` usually owns ``example.de``. This module asks
that domain for a page, so a business with a live site is not treated as a lead
without one.

Free mail providers (gmail.com, web.de, ...) say nothing about a website and
are skipped. Placeholder pages (parking, "coming soon", hoster defaults) are
not counted as a website either.
"""

from __future__ import annotations

import logging
import re
from typing import Callable, Optional

import httpx

logger = logging.getLogger(__name__)

USER_AGENT = "StudioAgent/0.1 (local business discovery research tool)"

# Addresses on these domains do not point at the business's own website.
FREE_EMAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "web.de",
        "gmx.de",
        "gmx.net",
        "gmx.at",
        "gmx.ch",
        "t-online.de",
        "yahoo.com",
        "yahoo.de",
        "hotmail.com",
        "hotmail.de",
        "outlook.com",
        "outlook.de",
        "live.de",
        "live.com",
        "msn.com",
        "aol.com",
        "icloud.com",
        "me.com",
        "freenet.de",
        "posteo.de",
        "mail.de",
        "mailbox.org",
        "1und1.de",
        "online.de",
        "arcor.de",
        "vodafone.de",
        "kabelmail.de",
        "bluewin.ch",
        "hispeed.ch",
        "sunrise.ch",
        "protonmail.com",
        "proton.me",
        "yandex.ru",
        "mail.ru",
        "seznam.cz",
        "wp.pl",
        "o2.pl",
        "interia.pl",
        "abv.bg",
        "mail.bg",
        "naver.com",
        "daum.net",
        "qq.com",
        "163.com",
        "126.com",
        "orange.fr",
        "free.fr",
        "laposte.net",
        "libero.it",
        "virgilio.it",
        "terra.com.br",
        "uol.com.br",
        "comcast.net",
        "verizon.net",
        "att.net",
        "cox.net",
        "sbcglobal.net",
        "bigpond.com",
        "optusnet.com.au",
        "xtra.co.nz",
        "shaw.ca",
        "telus.net",
        "rogers.com",
    }
)

# Text that shows a page is a placeholder, not the business's own site.
PLACEHOLDER_MARKERS = (
    "hier entsteht eine neue homepage",
    "hosted by one.com",
    "domain is for sale",
    "this domain is parked",
    "domain parked",
    "parked domain",
    "buy this domain",
    "domain kaufen",
    "coming soon",
    "under construction",
    "webhosting made simple",
    "sedo",
    "afternic",
    "dan.com",
    "default web site page",
    "future home of",
    "site not published",
)

MAX_BODY_BYTES = 200_000
MIN_BODY_BYTES = 500
BARE_TITLES = {"ok", "", "index", "home", "startseite", "untitled"}


def email_domain(email: Optional[str]) -> Optional[str]:
    """The part after the @ in an email address, lowercased."""
    if not email or "@" not in email:
        return None
    domain = email.rsplit("@", 1)[-1].strip().strip(".").lower()
    if not domain or "." not in domain:
        return None
    return domain


def probe_email_website(
    email: Optional[str],
    *,
    timeout: float = 8.0,
    get: Optional[Callable[[str], httpx.Response]] = None,
) -> Optional[str]:
    """Return the business's website when its email domain serves one.

    ``get`` lets tests pass fake responses. Any network problem means "no
    website found": a probe must never stop discovery.
    """
    domain = email_domain(email)
    if not domain or domain in FREE_EMAIL_DOMAINS:
        return None

    client = None
    try:
        if get is None:
            client = httpx.Client(
                follow_redirects=True,
                timeout=timeout,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
            )
            get = client.get
        for scheme in ("https://", "http://"):
            try:
                response = get(scheme + domain)
            except Exception:  # noqa: BLE001 - a dead domain is normal
                continue
            if _looks_like_real_site(response):
                return scheme + domain
    finally:
        if client is not None:
            client.close()
    return None


def _looks_like_real_site(response: httpx.Response) -> bool:
    if response.status_code >= 400:
        return False
    body = response.content[:MAX_BODY_BYTES]
    if len(body) < MIN_BODY_BYTES:
        return False
    text = body.decode(response.encoding or "utf-8", errors="ignore").lower()
    if any(marker in text for marker in PLACEHOLDER_MARKERS):
        return False
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S)
    title_text = re.sub(r"\s+", " ", title.group(1)).strip() if title else ""
    return title_text not in BARE_TITLES
