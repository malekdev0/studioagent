"""Discovery source contracts shared by adapters, the queue and the engine."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class SourceError(RuntimeError):
    """Raised when a source cannot complete a request."""


@dataclass(frozen=True)
class JobSpec:
    """Immutable snapshot of a discovery job, safe to pass to worker threads."""

    id: int
    source: str
    country: str
    region_key: str
    region_name: Optional[str]
    area_field: str
    area_code: str
    category: str
    attempts: int = 0


@dataclass(frozen=True)
class Subdivision:
    """A searchable geographic area inside a country."""

    code: str
    name: Optional[str]
    level: str  # "ISO3166-2" for subdivisions, "ISO3166-1" for whole country


class RawBusiness(BaseModel):
    """A business record exactly as delivered by a source (no invention)."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=512)
    category: str
    country: Optional[str] = None
    city: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    website: Optional[str] = None
    email: Optional[str] = None
    instagram: Optional[str] = None
    facebook: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    source: str
    source_id: str
    extra: dict[str, str] = Field(default_factory=dict)


@dataclass
class FetchResult:
    """Outcome of one source request."""

    businesses: list[RawBusiness] = field(default_factory=list)
    skipped: int = 0


class DiscoverySource(ABC):
    """Adapter interface for a permitted public business data source."""

    name: str

    @abstractmethod
    def fetch_businesses(
        self, job: JobSpec, contactable_only: bool = False
    ) -> FetchResult:
        """Fetch businesses for one area/category job.

        With ``contactable_only`` the source returns only businesses that can
        be emailed today: an email tag and no website tag. The target loops use
        it, because they search for emails and nothing else.
        """

    @abstractmethod
    def fetch_subdivisions(self, country: str) -> list[Subdivision]:
        """Return searchable areas for a country (or a single country-level area)."""

    def close(self) -> None:
        """Release network resources."""


def utc_timestamp() -> datetime:
    return datetime.utcnow()
