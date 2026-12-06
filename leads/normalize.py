"""Normalisation helpers used for duplicate detection and search."""

from __future__ import annotations

import re
import unicodedata
from typing import Optional
from urllib.parse import urlparse

# Legal suffixes are removed from business names so that "Acme Ltd" and
# "Acme" compare equal. Name equality alone never merges two businesses;
# location must agree too (see leads.manager.LeadManager).
_LEGAL_SUFFIXES = {
    "ltd",
    "limited",
    "llc",
    "inc",
    "incorporated",
    "corp",
    "corporation",
    "co",
    "gmbh",
    "ug",
    "ag",
    "sarl",
    "sas",
    "sprl",
    "bv",
    "nv",
    "cv",
    "oy",
    "ab",
    "as",
    "aps",
    "pty",
    "plc",
    "sa",
    "sl",
    "srl",
    "spa",
    "kg",
    "ohg",
    "mbh",
}


def normalize_text(value: Optional[str]) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_text = decomposed.encode("ascii", "ignore").decode("ascii")
    ascii_text = ascii_text.lower()
    ascii_text = re.sub(r"[^a-z0-9]+", " ", ascii_text)
    return re.sub(r"\s+", " ", ascii_text).strip()


def normalize_name(value: Optional[str]) -> str:
    normalized = normalize_text(value)
    if not normalized:
        return ""
    tokens = [token for token in normalized.split(" ") if token not in _LEGAL_SUFFIXES]
    return " ".join(tokens) or normalized


def normalize_city(value: Optional[str]) -> str:
    return normalize_text(value)


def normalize_address(value: Optional[str]) -> Optional[str]:
    normalized = normalize_text(value)
    return normalized or None


def website_domain(value: Optional[str]) -> Optional[str]:
    """Extract a comparable domain ("https://www.Example.com/x" -> example.com)."""
    if not value:
        return None
    candidate = value.strip()
    if not candidate:
        return None
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", candidate):
        candidate = "https://" + candidate
    try:
        host = urlparse(candidate).hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host or None


def clean_website(value: Optional[str]) -> Optional[str]:
    """Trim a website value and ensure it has a scheme (without inventing paths)."""
    if not value:
        return None
    candidate = value.strip()
    if not candidate:
        return None
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", candidate):
        candidate = "https://" + candidate
    return candidate
