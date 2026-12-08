"""Rule-based detection of website features (no AI, no external services).

The heuristics are deliberately conservative and evidence-based: every flag
keeps the strings that triggered it, so the dashboard can show *why* a site was
marked as having (or missing) a feature. Nothing here contacts anyone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

MAX_HTML_CHARS = 500_000
MAX_EVIDENCE = 6

_IGNORED_TAGS = {"script", "style", "noscript", "template"}
_CONTACT_HINTS = re.compile(
    r"contact|kontakt|contatti|contacto|contato|contate|kontak|kapcsolat|"
    r"iletisim|get[\s_-]?in[\s_-]?touch|reach[\s_-]?us",
    re.IGNORECASE,
)
_VIEWPORT_RE = re.compile(r"<meta[^>]+name\s*=\s*[\"']?viewport", re.IGNORECASE)
_HANDHELD_RE = re.compile(r"<meta[^>]+name\s*=\s*[\"']?handheldfriendly", re.IGNORECASE)
_RESPONSIVE_RE = re.compile(
    r"@media[^{]{0,80}\(max-width|bootstrap(?:\.min)?\.css|tailwind|foundation(?:\.min)?\.css",
    re.IGNORECASE,
)

_BOOKING_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bbook (?:an? |your )?appointment",
        r"\bbook (?:a |your )?(?:table|slot|session|class|room|stay|now)\b",
        r"\bbooking (?:system|form|online|engine)\b",
        r"\btermin (?:buchen|vereinbaren|reservieren)\b",
        r"\bprendre (?:un )?rendez[\s-]?vous\b",
        r"\bréservation en ligne\b",
        r"\breservar (?:cita|mesa|online)\b",
        r"\bprenota (?:ora|online|un tavolo)\b",
        r"\bagendar (?:cita|hora)\b",
        r"\bmake a reservation\b",
    )
]
_BOOKING_DOMAINS = (
    "calendly.com",
    "booksy.com",
    "setmore.com",
    "fresha.com",
    "treatwell.",
    "mindbodyonline.com",
    "simplybook.me",
    "acuty.com",
    "acutelyappointments.com",
    "squarespace.com/scheduling",
    "opentable.",
    "resy.com",
    "thefork.",
    "quandoo.",
    "vagaro.com",
    "bookwhen.com",
    "appointedd.com",
    "booking.com/hotel",
)

_ORDERING_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\border (?:online|now|ahead|food)\b",
        r"\bonline (?:ordering|order|bestellen|bestellung)\b",
        r"\bhome delivery\b",
        r"\bonline bestellen\b",
        r"\bcommander en ligne\b",
        r"\bpedir (?:online|a domicilio)\b",
        r"\bordina online\b",
        r"\bconsegna a domicilio\b",
        r"\bfood delivery\b",
        r"\btakeaway online\b",
    )
]
_ORDERING_DOMAINS = (
    "doordash.com",
    "ubereats.com",
    "deliveroo.",
    "just-eat.",
    "justeat.",
    "lieferando.",
    "grubhub.",
    "menulog.",
    "swiggy.com",
    "zomato.com",
    "talabat.com",
    "glovo.",
    "wolt.com",
    "foodpanda.",
    "deliveryhero.",
    "bringmeister.",
)

_ECOMMERCE_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\badd to (?:cart|bag|basket)\b",
        r"\bshopping (?:cart|bag|basket)\b",
        r"\bview (?:cart|basket)\b",
        r"\bcheckout\b",
        r"\bin den warenkorb\b",
        r"\bwarenkorb\b",
        r"\bajouter au panier\b",
        r"\bpanier\b",
        r"\bañadir al carrito\b",
        r"\bcarrito de compra\b",
        r"\baggiungi al carrello\b",
        r"\bbuy now\b",
        r"\bshop now\b",
    )
]
_ECOMMERCE_DOMAINS = (
    "shopify.com",
    "myshopify.com",
    "woocommerce",
    "bigcommerce",
    "magento",
    "prestashop",
    "wixstores",
    "ecwid",
    "snipcart",
    "gumroad.com",
    "squarespace.com/commerce",
    "stripe.com",
    "klarna.com",
)


@dataclass(frozen=True)
class Link:
    """An absolute http(s) link found on a page."""

    url: str
    text: str = ""

    @property
    def host(self) -> str:
        return (urlparse(self.url).hostname or "").lower()

    @property
    def path(self) -> str:
        return urlparse(self.url).path or "/"


@dataclass
class PageFeatures:
    """Everything the detectors can tell us about one HTML page."""

    title: str = ""
    has_viewport: bool = False
    mobile_indicators: bool = False
    contact_page_url: Optional[str] = None
    booking_evidence: list[str] = field(default_factory=list)
    ordering_evidence: list[str] = field(default_factory=list)
    ecommerce_evidence: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)

    # Contact details the site itself publishes (never guessed).
    email: Optional[str] = None
    instagram: Optional[str] = None
    facebook: Optional[str] = None


def parse_html(html: str) -> BeautifulSoup:
    return BeautifulSoup(html[:MAX_HTML_CHARS], "html.parser")


def page_text(soup: BeautifulSoup) -> str:
    """Lowercased visible text, ignoring scripts, styles and templates."""
    parts: list[str] = []
    for string in soup.find_all(string=True):
        parent = string.parent.name if string.parent is not None else ""
        if parent in _IGNORED_TAGS:
            continue
        parts.append(str(string))
    return re.sub(r"\s+", " ", " ".join(parts)).strip().lower()


def extract_links(soup: BeautifulSoup, base_url: str) -> list[Link]:
    """Resolve anchor hrefs to absolute http(s) URLs (deduplicated)."""
    seen: dict[str, str] = {}
    for anchor in soup.find_all("a", href=True):
        raw = str(anchor.get("href", "")).strip()
        if not raw or raw.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            continue
        try:
            url = urljoin(base_url, raw)
            parsed = urlparse(url)
        except ValueError:
            continue
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        url = urlunparse(parsed._replace(fragment=""))
        text = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True))[:200]
        if url not in seen or (not seen[url] and text):
            seen[url] = text
    return [Link(url=url, text=text) for url, text in seen.items()]


def is_same_site(link_url: str, site_url: str) -> bool:
    """True for links on the same host (or the ``www.`` variant)."""
    link_host = (urlparse(link_url).hostname or "").lower()
    site_host = (urlparse(site_url).hostname or "").lower()
    if not link_host or not site_host:
        return False
    if link_host == site_host:
        return True
    return link_host == f"www.{site_host}" or site_host == f"www.{link_host}"


def find_contact_page(features: PageFeatures, base_url: str) -> Optional[str]:
    """Pick the most plausible contact page among internal links."""
    best_url: Optional[str] = None
    best_score = 0
    base_host = (urlparse(base_url).hostname or "").lower()
    base_path = (urlparse(base_url).path or "/").rstrip("/")
    for link in features.links:
        if not is_same_site(link.url, base_url):
            continue
        if link.host not in {base_host, f"www.{base_host}"} and base_host not in {
            f"www.{link.host}",
            link.host,
        }:
            continue
        if (urlparse(link.url).path or "/").rstrip("/") == base_path:
            continue
        haystack = f"{link.path} {link.text}"
        if not _CONTACT_HINTS.search(haystack):
            continue
        score = 3
        if link.path.rstrip("/").lower().endswith(("contact", "kontakt", "contatti", "contacto")):
            score += 2
        if "contact" in link.path.lower() or "kontakt" in link.path.lower():
            score += 1
        if score > best_score:
            best_score = score
            best_url = link.url
    return best_url


def _evidence(
    text: str, links: list[Link], patterns: list[re.Pattern[str]], domains: tuple[str, ...]
) -> list[str]:
    found: list[str] = []
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            found.append(f'text: "{match.group(0).strip()}"')
    lowered_links = [(link.url.lower(), link) for link in links]
    for domain in domains:
        for url, link in lowered_links:
            if domain in url:
                found.append(f"link: {link.url}")
                break
    # Preserve order, drop duplicates.
    unique: list[str] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique[:MAX_EVIDENCE]


def analyse_page(html: str, base_url: str) -> PageFeatures:
    """Extract mobile, contact, booking, ordering and ecommerce signals."""
    if not html:
        return PageFeatures()

    soup = parse_html(html)
    text = page_text(soup)
    links = extract_links(soup, base_url)

    features = PageFeatures(
        title=(soup.title.get_text(" ", strip=True) if soup.title else "")[:300],
        has_viewport=bool(_VIEWPORT_RE.search(html)),
        links=links,
    )
    features.mobile_indicators = bool(
        features.has_viewport
        or _HANDHELD_RE.search(html)
        or _RESPONSIVE_RE.search(html)
    )
    features.contact_page_url = find_contact_page(features, base_url)

    from leads.contacts import extract_contacts

    contacts = extract_contacts(html, base_url)
    features.email = contacts["email"]
    features.instagram = contacts["instagram"]
    features.facebook = contacts["facebook"]

    link_text = " ".join(link.text for link in links)
    combined = f"{text} {link_text}"

    features.booking_evidence = _evidence(
        combined, links, _BOOKING_PATTERNS, _BOOKING_DOMAINS
    )
    features.ordering_evidence = _evidence(
        combined, links, _ORDERING_PATTERNS, _ORDERING_DOMAINS
    )
    features.ecommerce_evidence = _evidence(
        combined, links, _ECOMMERCE_PATTERNS, _ECOMMERCE_DOMAINS
    )
    return features


def merge_features(primary: PageFeatures, extra: PageFeatures) -> PageFeatures:
    """Combine signals from several pages of the same site."""
    known = {link.url for link in primary.links}
    links = list(primary.links) + [link for link in extra.links if link.url not in known]

    def combine(first: list[str], second: list[str]) -> list[str]:
        merged: list[str] = []
        for item in first + second:
            if item not in merged:
                merged.append(item)
        return merged[:MAX_EVIDENCE]

    return PageFeatures(
        title=primary.title or extra.title,
        has_viewport=primary.has_viewport or extra.has_viewport,
        mobile_indicators=primary.mobile_indicators or extra.mobile_indicators,
        contact_page_url=primary.contact_page_url or extra.contact_page_url,
        booking_evidence=combine(primary.booking_evidence, extra.booking_evidence),
        ordering_evidence=combine(primary.ordering_evidence, extra.ordering_evidence),
        ecommerce_evidence=combine(primary.ecommerce_evidence, extra.ecommerce_evidence),
        links=links,
        email=primary.email or extra.email,
        instagram=primary.instagram or extra.instagram,
        facebook=primary.facebook or extra.facebook,
    )
