"""Contact details: normalisation, extraction and chat links.

Everything here works from data a business published itself (an OpenStreetMap
tag or a link on its own website). Nothing is guessed or generated: when a value
is missing the result is ``None`` and the dashboard says "no contact".

Extraction is deliberately conservative. A scrape of a page can produce noise
(image file names look like addresses, "example.com" placeholders, the site
builder's own account), so the reject lists below are part of the guarantee that
the app never invents a contact.
"""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import parse_qs, urlparse

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

# File names that look like addresses, and addresses that are never a business.
_NON_CONTACT_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".css",
    ".js",
)
_PLACEHOLDER_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "domain.com",
    "yourdomain.com",
    "email.com",
    "sentry.io",
    "wixpress.com",
    "sentry-next.wixpress.com",
}
_PLACEHOLDER_LOCAL_PARTS = {
    "you@example.com",
    "name@example.com",
    "email@example.com",
    "your@email.com",
}

_INSTAGRAM_HOSTS = {
    "instagram.com",
    "www.instagram.com",
    "m.instagram.com",
    "instagr.am",
}
_INSTAGRAM_RESERVED = {
    "p",
    "reel",
    "reels",
    "explore",
    "accounts",
    "stories",
    "tv",
    "share",
    "directory",
    "about",
}

_FACEBOOK_HOSTS = {
    "facebook.com",
    "www.facebook.com",
    "m.facebook.com",
    "fb.com",
    "www.fb.com",
}
_FACEBOOK_RESERVED = {
    "sharer",
    "sharer.php",
    "share",
    "share.php",
    "dialog",
    "plugins",
    "tr",
    "events",
    "groups",
    "watch",
    "marketplace",
    "login",
    "help",
}


def clean_email(value: Optional[str]) -> Optional[str]:
    """A usable email address from a tag, mailto: link or page text."""
    if not value:
        return None
    candidate = str(value).strip()
    if candidate.lower().startswith("mailto:"):
        candidate = candidate[7:]
    # mailto: can carry ?subject=...; cut it before validating.
    candidate = candidate.split("?", 1)[0].strip()
    match = EMAIL_RE.search(candidate)
    if match is None:
        return None
    candidate = match.group(0).strip(".,;:<>()[]\"'")
    lowered = candidate.lower()
    if any(lowered.endswith(suffix) for suffix in _NON_CONTACT_SUFFIXES):
        return None
    local_part, _, domain = lowered.partition("@")
    if not local_part or not domain:
        return None
    if domain in _PLACEHOLDER_DOMAINS or lowered in _PLACEHOLDER_LOCAL_PARTS:
        return None
    if domain.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg")):
        return None
    if len(candidate) > 320:
        return None
    return candidate


def instagram_handle(value: Optional[str]) -> Optional[str]:
    """A bare Instagram handle from ``@name``, ``name`` or a profile URL."""
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    lowered = raw.lower()
    if "instagram.com" in lowered or lowered.startswith(("http://", "https://")):
        url = raw if "://" in raw else f"https://{raw.lstrip('/')}"
        parsed = urlparse(url)
        if (parsed.hostname or "").lower() not in _INSTAGRAM_HOSTS:
            return None
        parts = [part for part in parsed.path.split("/") if part]
        if not parts:
            return None
        raw = parts[0]
        if raw.lower() in _INSTAGRAM_RESERVED:
            return None
    handle = raw.lstrip("@").strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9._]{1,40}", handle):
        return None
    return handle.lower()


def facebook_page(value: Optional[str]) -> Optional[str]:
    """A Facebook page URL from a URL, ``/page`` path or bare page name."""
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    lowered = raw.lower()
    looks_like_url = lowered.startswith(("http://", "https://", "www.")) or (
        "facebook.com" in lowered or "fb.com" in lowered or "fb.me" in lowered
    )
    if looks_like_url:
        url = raw if "://" in raw else f"https://{raw.lstrip('/')}"
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if host not in _FACEBOOK_HOSTS and not host.endswith(".facebook.com"):
            return None
        parts = [part for part in parsed.path.split("/") if part]
        if not parts:
            return None
        first = parts[0].lower()
        if first in _FACEBOOK_RESERVED:
            return None
        if first == "profile.php":
            page_id = parse_qs(parsed.query).get("id", [""])[0]
            if not page_id.isdigit():
                return None
            return f"https://www.facebook.com/profile.php?id={page_id}"
        if first == "pages" and len(parts) >= 2:
            return f"https://www.facebook.com/pages/{parts[1]}"
        if not re.fullmatch(r"[A-Za-z0-9._\-]{2,100}", parts[0]):
            return None
        return f"https://www.facebook.com/{parts[0]}"

    page = raw.lstrip("@").strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9._\-]{2,100}", page):
        return None
    return f"https://www.facebook.com/{page}"


def extract_contacts(html: str, base_url: str = "") -> dict[str, Optional[str]]:
    """Best-effort contact details published on one page of a website.

    Returns ``{"email", "instagram", "facebook"}`` with ``None`` for anything
    the page does not publish. The first reliable value wins; ``mailto:`` links
    are preferred over plain text so a footer address is not mistaken for an
    analytics address.
    """
    result: dict[str, Optional[str]] = {
        "email": None,
        "instagram": None,
        "facebook": None,
    }
    if not html:
        return result

    from bs4 import BeautifulSoup  # local import: only needed while inspecting

    soup = BeautifulSoup(html[:500_000], "html.parser")

    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        if not href:
            continue
        lowered = href.lower()
        if result["email"] is None and lowered.startswith("mailto:"):
            result["email"] = clean_email(href)
        if result["instagram"] is None and "instagram.com" in lowered:
            result["instagram"] = instagram_handle(href)
        if result["facebook"] is None and (
            "facebook.com" in lowered or "fb.me" in lowered
        ):
            result["facebook"] = facebook_page(href)
        if all(result.values()):
            return result

    text = soup.get_text(" ", strip=True)
    if result["email"] is None:
        for match in EMAIL_RE.finditer(text):
            candidate = clean_email(match.group(0))
            if candidate:
                result["email"] = candidate
                break

    return result


def instagram_dm_link(handle: Optional[str]) -> Optional[str]:
    """The direct-message composer for a handle (opens the app/web chat)."""
    if not handle:
        return None
    return f"https://ig.me/m/{handle.lstrip('@')}"


def facebook_dm_link(page_url: Optional[str]) -> Optional[str]:
    """The Messenger composer for a page, when the page has a username."""
    if not page_url:
        return None
    parsed = urlparse(page_url)
    parts = [part for part in parsed.path.split("/") if part]
    if not parts:
        return None
    first = parts[0]
    if first.lower() == "profile.php":
        return page_url
    if first.lower() == "pages" and len(parts) >= 2:
        first = parts[1]
    return f"https://m.me/{first}"
