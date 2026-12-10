"""Application settings.

Settings are validated with Pydantic and persisted in the local database
(UserSettings table) so they survive restarts and are shared by every process
that opens the same database.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from config.categories import ALL_CATEGORY_KEYS
from config.countries import DEFAULT_COUNTRIES

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
LOG_DIR = PROJECT_ROOT / "logs"

SETTINGS_KEY = "app_settings"
CURRENT_SETTINGS_VERSION = 6

# The pause the app keeps between two automatic emails. It is fixed: every
# loop type uses it, and no setting can change it.
EMAIL_GAP_SECONDS = 2

# Channels outreach can use, in the default priority order.
OUTREACH_CHANNELS: tuple[str, ...] = ("instagram", "email", "facebook")
SMTP_SECURITY = ("ssl", "starttls", "none")
SMTP_PASSWORD_ENV = "STUDIOAGENT_SMTP_PASSWORD"


def smtp_password_secret() -> str:
    """The SMTP password from Streamlit secrets, then the environment.

    Streamlit Community Cloud does not copy secrets into ``os.environ``, so the
    secret has to be read from ``st.secrets`` directly. Returns an empty string
    when neither place is configured.
    """
    try:
        import streamlit as st

        try:
            value = st.secrets[SMTP_PASSWORD_ENV]
        except Exception:  # noqa: BLE001 - no secrets file, or not in Streamlit
            value = None
        if value:
            return str(value).strip()
    except Exception:  # noqa: BLE001 - Streamlit not installed in a plain script
        pass
    value = os.environ.get(SMTP_PASSWORD_ENV)
    return value.strip() if value else ""


DEFAULT_EMAIL_SUBJECT = "A quick idea for {business}"
DEFAULT_EMAIL_BODY = (
    "Hi {business},\n\n"
    "I came across your business while looking at {industry} businesses in {city}, "
    "and I had an idea that might be useful to you.\n\n"
    "If you are open to it, just reply to this email and I will send over a couple "
    "of examples and the details. No obligation at all.\n\n"
    "Kind regards,\n{my_name}"
)
DEFAULT_DM_BODY = (
    "Hi {business}! I came across your business while looking at {industry} "
    "businesses in {city}. I help local businesses with their online presence and "
    "had an idea that might be useful to you. Would you like me to send over a "
    "couple of examples?\n\n{my_name}"
)

# How long one autopilot loop keeps searching before it inspects and scores.
# One minute is not offered: the loop needs longer to discover anything.
SEARCH_MINUTE_CHOICES: tuple[int, ...] = (2, 5, 10, 30)

# Public Overpass instances tried in order. The main server regularly answers
# 502 "at capacity" while its worker queue is full, so a request that cannot be
# served is retried on the next instance instead of failing the whole search.
DEFAULT_OVERPASS_ENDPOINTS: tuple[str, ...] = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)

logger = logging.getLogger(__name__)


class DiscoverySettings(BaseModel):
    """Everything the discovery engine needs to operate."""

    countries: list[str] = Field(default_factory=lambda: list(DEFAULT_COUNTRIES))
    categories: list[str] = Field(default_factory=lambda: list(ALL_CATEGORY_KEYS))

    # Categories the user filtered out: never planned, inspected or scored again,
    # and hidden from the dashboard lists.
    excluded_categories: list[str] = Field(default_factory=list)

    # OpenStreetMap / Overpass behaviour
    overpass_endpoint: str = "https://overpass-api.de/api/interpreter"
    # Fallbacks used when the primary endpoint is at capacity.
    overpass_endpoints: list[str] = Field(
        default_factory=lambda: list(DEFAULT_OVERPASS_ENDPOINTS)
    )
    request_timeout_seconds: int = Field(120, ge=10, le=600)
    min_seconds_between_requests: float = Field(1.0, ge=0.0, le=60.0)
    result_limit_per_job: int = Field(200, ge=5, le=2000)

    # How long each loop keeps searching OpenStreetMap before moving on to
    # inspection and scoring. Chosen from the sidebar when starting autopilot.
    search_minutes: int = Field(5, ge=2, le=30)

    # Cycle behaviour
    max_jobs_per_cycle: int = Field(12, ge=1, le=50)
    concurrency: int = Field(4, ge=1, le=12)
    cycle_interval_minutes: int = Field(60, ge=1, le=10080)
    revisit_interval_hours: int = Field(168, ge=1, le=8760)
    max_attempts: int = Field(3, ge=1, le=10)
    auto_build_plan: bool = True
    max_new_jobs_per_cycle: int = Field(500, ge=1, le=5000)
    max_plan_countries_per_cycle: int = Field(2, ge=1, le=20)

    @field_validator("countries")
    @classmethod
    def _normalise_countries(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for code in value:
            code = str(code).strip().upper()
            if len(code) != 2 or not code.isalpha():
                raise ValueError(f"Invalid ISO 3166-1 alpha-2 country code: {code!r}")
            if code not in cleaned:
                cleaned.append(code)
        if not cleaned:
            raise ValueError("At least one discovery country is required")
        return cleaned

    @field_validator("categories")
    @classmethod
    def _validate_categories(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for key in value:
            key = str(key).strip()
            if key not in ALL_CATEGORY_KEYS:
                raise ValueError(f"Unknown business category: {key!r}")
            if key not in cleaned:
                cleaned.append(key)
        if not cleaned:
            raise ValueError("At least one discovery category is required")
        return cleaned

    @field_validator("search_minutes")
    @classmethod
    def _validate_search_minutes(cls, value: int) -> int:
        if int(value) not in SEARCH_MINUTE_CHOICES:
            allowed = ", ".join(str(choice) for choice in SEARCH_MINUTE_CHOICES)
            raise ValueError(f"Search time must be one of: {allowed} minutes")
        return int(value)

    @field_validator("overpass_endpoints")
    @classmethod
    def _validate_endpoints(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for endpoint in value:
            endpoint = str(endpoint).strip()
            if not endpoint:
                continue
            if not endpoint.startswith(("http://", "https://")):
                raise ValueError(
                    f"Overpass endpoints must be http(s) URLs: {endpoint!r}"
                )
            if endpoint not in cleaned:
                cleaned.append(endpoint)
        if not cleaned:
            raise ValueError("At least one Overpass endpoint is required")
        return cleaned

    @field_validator("excluded_categories")
    @classmethod
    def _validate_excluded_categories(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for key in value:
            key = str(key).strip()
            if key not in ALL_CATEGORY_KEYS:
                raise ValueError(f"Unknown business category: {key!r}")
            if key not in cleaned:
                cleaned.append(key)
        return cleaned

    @model_validator(mode="after")
    def _keep_one_category(self) -> "DiscoverySettings":
        if set(self.categories) <= set(self.excluded_categories):
            raise ValueError(
                "At least one discovery category has to stay enabled for discovery to run"
            )
        return self

    @property
    def effective_overpass_endpoints(self) -> list[str]:
        """Endpoints in the order they are tried: primary first, then fallbacks."""
        ordered: list[str] = []
        for endpoint in (self.overpass_endpoint, *self.overpass_endpoints):
            endpoint = (endpoint or "").strip()
            if endpoint and endpoint not in ordered:
                ordered.append(endpoint)
        return ordered

    @property
    def effective_categories(self) -> list[str]:
        """Categories discovery may plan, with the user's filters applied."""
        excluded = set(self.excluded_categories)
        return [key for key in self.categories if key not in excluded]


class InspectionSettings(BaseModel):
    """Everything the website inspector needs to operate.

    Defaults are polite: one request at a time per host, a small number of
    pages per site, and robots.txt respected.
    """

    enabled: bool = True
    request_timeout_seconds: int = Field(15, ge=5, le=120)
    max_pages_per_site: int = Field(2, ge=1, le=10)
    max_links_to_check: int = Field(10, ge=0, le=50)
    max_sites_per_run: int = Field(20, ge=1, le=100)
    concurrency: int = Field(4, ge=1, le=12)
    min_seconds_between_requests: float = Field(1.0, ge=0.0, le=60.0)
    revisit_after_days: int = Field(30, ge=1, le=365)
    retry_after_hours: int = Field(24, ge=1, le=720)
    respect_robots_txt: bool = True
    user_agent: str = "StudioAgent/0.2 (local business research tool)"

    @field_validator("user_agent")
    @classmethod
    def _validate_user_agent(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("A user agent is required")
        if len(value) > 200:
            raise ValueError("The user agent must be 200 characters or fewer")
        return value


class ScoringSettings(BaseModel):
    """Thresholds and batch size for opportunity analysis and lead scoring."""

    max_leads_per_run: int = Field(500, ge=1, le=5000)
    hot_threshold: int = Field(65, ge=0, le=100)
    warm_threshold: int = Field(45, ge=0, le=100)
    cold_threshold: int = Field(25, ge=0, le=100)

    @model_validator(mode="after")
    def _validate_thresholds(self) -> "ScoringSettings":
        if not (self.hot_threshold > self.warm_threshold > self.cold_threshold):
            raise ValueError(
                "Priority thresholds must satisfy hot > warm > cold"
            )
        return self


LOOP_MODE_STANDARD = "standard"
LOOP_MODE_TARGET = "target"
LOOP_MODE_CUSTOM = "custom"
LOOP_MODES: tuple[str, ...] = (LOOP_MODE_STANDARD, LOOP_MODE_TARGET, LOOP_MODE_CUSTOM)


class SchedulerSettings(BaseModel):
    """The autopilot loop: discovery, inspection and scoring one after another.

    A single interval controls how long the scheduler waits after a completed
    loop before starting the next one.
    """

    loop_interval_minutes: int = Field(20, ge=1, le=10080)
    run_immediately: bool = True
    # Off means a Start runs one loop and stops; nothing repeats on a timer.
    auto_repeat: bool = True

    # standard: one search cycle, then inspection, scoring and email.
    # target (the "100-loop"): keep searching until this many businesses without
    # a website and with an email address are waiting for a message, because the
    # daily email limit caps how many can be sent anyway.
    loop_mode: str = LOOP_MODE_STANDARD
    target_emails: int = Field(100, ge=1, le=200)
    # The custom loop: how many emails one run may send. Set it to the number
    # left in today's allowance.
    custom_emails: int = Field(15, ge=1, le=200)

    @field_validator("loop_mode")
    @classmethod
    def _validate_loop_mode(cls, value: str) -> str:
        value = str(value).strip().lower()
        if value not in LOOP_MODES:
            raise ValueError(f"Unknown loop mode: {value!r}")
        return value

    def intervals(self) -> dict[str, int]:
        """Task name -> interval in minutes (one task: the full loop)."""
        from database.models import TASK_PIPELINE

        return {TASK_PIPELINE: self.loop_interval_minutes}


class OutreachSettings(BaseModel):
    """Who the messages come from, how they are sent, and the templates.

    Instagram and Facebook cannot be messaged by an app (Meta only allows
    replies inside an existing conversation), so those channels produce a
    prepared message and a chat link for the user to paste and send. Email is
    the only channel this app sends itself, and only after the user confirms.
    """

    # The user's identity, used in the templates and the email headers.
    sender_name: str = ""
    sender_email: str = ""
    sender_instagram: str = ""
    sender_facebook: str = ""

    # Which channel wins when a business has more than one way to reach it.
    priority: list[str] = Field(default_factory=lambda: list(OUTREACH_CHANNELS))

    # Templates. Placeholders: {business} {city} {industry} {country}
    # {website} {my_name}. Unknown braces are left untouched.
    email_subject: str = DEFAULT_EMAIL_SUBJECT
    email_body: str = DEFAULT_EMAIL_BODY
    dm_body: str = DEFAULT_DM_BODY

    # SMTP. Gmail and most providers accept an app password here; the password
    # can also come from the STUDIOAGENT_SMTP_PASSWORD environment variable so
    # it never has to be stored in the database or the repository.
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = Field(465, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_security: str = "ssl"

    # Guard rails: a daily cap, a fixed gap between sends, and no repeat
    # messages unless the user explicitly allows a re-contact window.
    daily_limit: int = Field(20, ge=1, le=200)
    min_seconds_between_sends: int = Field(EMAIL_GAP_SECONDS, ge=0, le=600)
    recontact_days: int = Field(0, ge=0, le=3650)

    # When on, every autopilot loop emails the businesses that published an
    # email address, with the saved template, inside the daily cap.
    auto_send: bool = False

    @field_validator("min_seconds_between_sends")
    @classmethod
    def _fixed_gap(cls, value: int) -> int:
        """The gap is the same everywhere, including settings saved earlier."""
        return EMAIL_GAP_SECONDS

    @field_validator("priority")
    @classmethod
    def _validate_priority(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for channel in value:
            channel = str(channel).strip().lower()
            if channel not in OUTREACH_CHANNELS:
                raise ValueError(f"Unknown outreach channel: {channel!r}")
            if channel in cleaned:
                raise ValueError("Each outreach channel can appear only once")
            cleaned.append(channel)
        if not cleaned:
            raise ValueError("At least one outreach channel is required")
        return cleaned

    @field_validator("smtp_security")
    @classmethod
    def _validate_security(cls, value: str) -> str:
        value = str(value).strip().lower()
        if value not in SMTP_SECURITY:
            raise ValueError(f"Unknown SMTP security mode: {value!r}")
        return value

    @field_validator("sender_email")
    @classmethod
    def _validate_address(cls, value: str) -> str:
        value = str(value).strip()
        if value and "@" not in value:
            raise ValueError(f"Not an email address: {value!r}")
        return value

    @field_validator("smtp_username")
    @classmethod
    def _clean_username(cls, value: str) -> str:
        """Any login the provider gives: an address, or a bare word.

        Resend uses the literal word ``resend`` and Mailgun uses
        ``postmaster@domain``, so a login is not always an email address.
        """
        return str(value or "").strip()

    @field_validator("sender_instagram")
    @classmethod
    def _clean_instagram(cls, value: str) -> str:
        return str(value or "").strip().lstrip("@")

    @property
    def email_ready(self) -> bool:
        """True when an email could actually leave this machine."""
        password = smtp_password_secret() or self.smtp_password
        return bool(self.smtp_host.strip() and password and self.smtp_username.strip())


class AppSettings(BaseModel):
    version: int = CURRENT_SETTINGS_VERSION
    discovery: DiscoverySettings = Field(default_factory=DiscoverySettings)
    inspection: InspectionSettings = Field(default_factory=InspectionSettings)
    scoring: ScoringSettings = Field(default_factory=ScoringSettings)
    scheduler: SchedulerSettings = Field(default_factory=SchedulerSettings)
    outreach: OutreachSettings = Field(default_factory=OutreachSettings)


def default_settings() -> AppSettings:
    return AppSettings()


def load_settings(session: Session) -> AppSettings:
    """Load persisted settings, falling back to defaults when absent/corrupt."""
    from database.models import UserSettings

    row = session.scalar(select(UserSettings).where(UserSettings.key == SETTINGS_KEY))
    if row is None or not row.value:
        return default_settings()
    try:
        data = json.loads(row.value)
        # Settings saved before the 1-minute window was removed are repaired
        # in place instead of rejecting the whole settings object.
        discovery = data.get("discovery") if isinstance(data, dict) else None
        if isinstance(discovery, dict):
            minutes = discovery.get("search_minutes")
            if minutes not in SEARCH_MINUTE_CHOICES:
                discovery["search_minutes"] = min(SEARCH_MINUTE_CHOICES)
                row.value = json.dumps(data)
                session.commit()
        return AppSettings.model_validate(data)
    except Exception:  # noqa: BLE001 - corrupted settings must never crash the app
        logger.exception("Stored settings are invalid; falling back to defaults")
        return default_settings()


def save_settings(session: Session, settings: AppSettings) -> None:
    """Persist settings, creating or updating the row as needed."""
    from database.models import UserSettings

    payload = settings.model_dump_json(indent=2)
    row = session.scalar(select(UserSettings).where(UserSettings.key == SETTINGS_KEY))
    if row is None:
        session.add(UserSettings(key=SETTINGS_KEY, value=payload))
    else:
        row.value = payload
    session.commit()
