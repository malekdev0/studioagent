"""Application settings.

Settings are validated with Pydantic and persisted in the local database
(UserSettings table) so they survive restarts and are shared by every process
that opens the same database.
"""

from __future__ import annotations

import logging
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
CURRENT_SETTINGS_VERSION = 4

logger = logging.getLogger(__name__)


class DiscoverySettings(BaseModel):
    """Everything the discovery engine needs to operate."""

    countries: list[str] = Field(default_factory=lambda: list(DEFAULT_COUNTRIES))
    categories: list[str] = Field(default_factory=lambda: list(ALL_CATEGORY_KEYS))

    # OpenStreetMap / Overpass behaviour
    overpass_endpoint: str = "https://overpass-api.de/api/interpreter"
    request_timeout_seconds: int = Field(120, ge=10, le=600)
    min_seconds_between_requests: float = Field(2.0, ge=0.0, le=60.0)
    result_limit_per_job: int = Field(200, ge=5, le=2000)

    # Cycle behaviour
    max_jobs_per_cycle: int = Field(4, ge=1, le=50)
    concurrency: int = Field(2, ge=1, le=8)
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


class InspectionSettings(BaseModel):
    """Everything the website inspector needs to operate.

    Defaults are polite: one request at a time per host, a small number of
    pages per site, and robots.txt respected.
    """

    enabled: bool = True
    request_timeout_seconds: int = Field(15, ge=5, le=120)
    max_pages_per_site: int = Field(2, ge=1, le=10)
    max_links_to_check: int = Field(10, ge=0, le=50)
    max_sites_per_run: int = Field(10, ge=1, le=100)
    concurrency: int = Field(2, ge=1, le=8)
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


class SchedulerSettings(BaseModel):
    """Which batches the background scheduler runs, and how often.

    Discovery and inspection are independent: a fast discovery schedule with a
    slower inspection schedule keeps new leads arriving while keeping the load
    on other people's websites low.
    """

    discovery_enabled: bool = True
    inspection_enabled: bool = True
    discovery_interval_minutes: int = Field(60, ge=1, le=10080)
    inspection_interval_minutes: int = Field(120, ge=1, le=10080)
    run_immediately: bool = False

    @model_validator(mode="after")
    def _require_a_task(self) -> "SchedulerSettings":
        if not (self.discovery_enabled or self.inspection_enabled):
            raise ValueError(
                "Enable discovery, website inspection, or both; otherwise there is nothing to schedule"
            )
        return self

    def intervals(self) -> dict[str, int]:
        """Task name -> interval in minutes, for the tasks that are enabled."""
        result: dict[str, int] = {}
        if self.discovery_enabled:
            result["discovery"] = self.discovery_interval_minutes
        if self.inspection_enabled:
            result["inspection"] = self.inspection_interval_minutes
        return result


class AppSettings(BaseModel):
    version: int = CURRENT_SETTINGS_VERSION
    discovery: DiscoverySettings = Field(default_factory=DiscoverySettings)
    inspection: InspectionSettings = Field(default_factory=InspectionSettings)
    scoring: ScoringSettings = Field(default_factory=ScoringSettings)
    scheduler: SchedulerSettings = Field(default_factory=SchedulerSettings)


def default_settings() -> AppSettings:
    return AppSettings()


def load_settings(session: Session) -> AppSettings:
    """Load persisted settings, falling back to defaults when absent/corrupt."""
    from database.models import UserSettings

    row = session.scalar(select(UserSettings).where(UserSettings.key == SETTINGS_KEY))
    if row is None or not row.value:
        return default_settings()
    try:
        return AppSettings.model_validate_json(row.value)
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
