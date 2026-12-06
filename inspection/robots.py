"""Robots.txt handling for the website checker.

Implements the parts of RFC 9309 a single-site checker needs: user-agent
groups, ``Allow``/``Disallow`` rules, ``*`` and ``$`` wildcards, longest-match
precedence (``Allow`` wins ties) and ``Crawl-delay``. A missing or unreachable
robots.txt means "no restrictions", which is the standard behaviour.

The crawl delay is applied conservatively: every matching group's value is
used, and the largest one wins.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse, urlunparse


@dataclass(frozen=True)
class RobotsRule:
    """One Allow/Disallow line, compiled for matching."""

    pattern: str
    allow: bool
    regex: re.Pattern[str]

    @classmethod
    def build(cls, pattern: str, allow: bool) -> "RobotsRule":
        pattern = pattern.strip()
        anchored = pattern.endswith("$")
        if anchored:
            pattern = pattern[:-1]
        regex = re.escape(pattern).replace(r"\*", ".*")
        regex = "^" + regex + ("$" if anchored else "")
        return cls(pattern=pattern, allow=allow, regex=re.compile(regex))


@dataclass
class RobotsPolicy:
    """The rules that apply to one user agent on one host."""

    rules: list[RobotsRule] = field(default_factory=list)
    crawl_delay: Optional[float] = None
    source: str = "missing"  # "file", "missing", "error" or "ignored"

    def allows(self, path: str = "/") -> bool:
        """True when the path may be fetched (longest match wins, Allow on ties)."""
        if not path.startswith("/"):
            path = "/" + path
        best: Optional[RobotsRule] = None
        for rule in self.rules:
            if not rule.regex.match(path):
                continue
            if (
                best is None
                or len(rule.pattern) > len(best.pattern)
                or (len(rule.pattern) == len(best.pattern) and rule.allow)
            ):
                best = rule
        return True if best is None else best.allow


def parse_robots(text: str, user_agent: str = "*") -> RobotsPolicy:
    """Parse robots.txt content and keep the groups relevant to ``user_agent``."""
    groups: list[tuple[list[str], list[RobotsRule]]] = []
    agents: list[str] = []
    rules: list[RobotsRule] = []
    crawl_delay: Optional[float] = None

    def flush() -> None:
        nonlocal agents, rules
        if agents:
            groups.append((agents, rules))
        agents = []
        rules = []

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()

        if key == "user-agent":
            if rules:
                flush()  # a new group starts after rules
            agents.append(value.lower())
        elif key in {"allow", "disallow"}:
            if not agents or value == "":
                continue
            # A bare "Disallow:" allows everything, so it becomes no rule.
            rules.append(RobotsRule.build(value, allow=(key == "allow")))
        elif key == "crawl-delay":
            try:
                delay = float(value)
            except ValueError:
                continue
            if delay >= 0:
                crawl_delay = delay if crawl_delay is None else max(crawl_delay, delay)

    flush()

    agent_token = user_agent.lower()
    specific: list[list[RobotsRule]] = []
    wildcard: list[list[RobotsRule]] = []
    for group_agents, group_rules in groups:
        for agent in group_agents:
            if agent == "*":
                wildcard.append(group_rules)
            elif agent and agent in agent_token:
                specific.append(group_rules)

    chosen = specific or wildcard
    combined: list[RobotsRule] = []
    for group_rules in chosen:
        combined.extend(group_rules)

    return RobotsPolicy(rules=combined, crawl_delay=crawl_delay)


def robots_url(url: str) -> str:
    """The robots.txt URL for a site (scheme + host, no path)."""
    parsed = urlparse(url)
    return urlunparse((parsed.scheme or "https", parsed.netloc, "/robots.txt", "", "", ""))


def site_host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()
