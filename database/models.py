"""SQLAlchemy models for StudioAgent."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    """Naive UTC timestamp (SQLite friendly, comparable across rows)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


LEAD_STATUSES: tuple[str, ...] = (
    "new",
    "interested",
    "contacted",
    "replied",
    "client",
    "not_interested",
    "archived",
)

LEAD_STATUS_LABELS: dict[str, str] = {
    "new": "New",
    "interested": "Interested",
    "contacted": "Contacted",
    "replied": "Replied",
    "client": "Client",
    "not_interested": "Not interested",
    "archived": "Archived",
}

BUSINESS_ACTIVITY_NOTE = "note"
BUSINESS_ACTIVITY_STATUS = "status_change"
BUSINESS_ACTIVITY_TAG = "tag_change"
BUSINESS_ACTIVITY_FAVORITE = "favorite_change"


class Business(Base):
    __tablename__ = "businesses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    name_normalized: Mapped[str] = mapped_column(String(512), nullable=False, index=True)

    category: Mapped[Optional[str]] = mapped_column(String(128), index=True)
    country: Mapped[Optional[str]] = mapped_column(String(2), index=True)
    city: Mapped[Optional[str]] = mapped_column(String(255), index=True)
    address: Mapped[Optional[str]] = mapped_column(String(1024))
    address_normalized: Mapped[Optional[str]] = mapped_column(String(1024))
    phone: Mapped[Optional[str]] = mapped_column(String(64))
    website: Mapped[Optional[str]] = mapped_column(String(2048))
    website_domain: Mapped[Optional[str]] = mapped_column(String(255), index=True)

    # Contact details, from the source record or the business's own website.
    # Nothing here is guessed: a value exists only when it was published.
    email: Mapped[Optional[str]] = mapped_column(String(320), index=True)
    instagram: Mapped[Optional[str]] = mapped_column(String(128))
    facebook: Mapped[Optional[str]] = mapped_column(String(512))

    # Set when the user sends (or copies) a message; never set automatically by
    # discovery. This is the duplicate guard for outreach.
    contacted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, index=True)
    contacted_via: Mapped[Optional[str]] = mapped_column(String(32))

    latitude: Mapped[Optional[float]] = mapped_column(Float)
    longitude: Mapped[Optional[float]] = mapped_column(Float)

    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    source_id: Mapped[str] = mapped_column(String(128), nullable=False)

    discovered_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    last_updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    # Manually managed lead data (statuses are never set by discovery).
    status: Mapped[str] = mapped_column(String(32), default="new", nullable=False, index=True)
    is_favorite: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    tags: Mapped[Optional[str]] = mapped_column(String(512))
    notes: Mapped[Optional[str]] = mapped_column(Text)

    inspections: Mapped[list["WebsiteInspection"]] = relationship(
        back_populates="business", cascade="all, delete-orphan", order_by="WebsiteInspection.inspected_at.desc()"
    )
    opportunities: Mapped[list["Opportunity"]] = relationship(
        back_populates="business", cascade="all, delete-orphan", order_by="Opportunity.detected_at.desc()"
    )
    scores: Mapped[list["LeadScore"]] = relationship(
        back_populates="business", cascade="all, delete-orphan", order_by="LeadScore.calculated_at.desc()"
    )
    activities: Mapped[list["LeadActivity"]] = relationship(
        back_populates="business", cascade="all, delete-orphan", order_by="LeadActivity.created_at.desc()"
    )
    outreach_messages: Mapped[list["OutreachMessage"]] = relationship(
        back_populates="business",
        cascade="all, delete-orphan",
        order_by="OutreachMessage.created_at.desc()",
    )

    __table_args__ = (
        UniqueConstraint("source", "source_id", name="uq_business_source_record"),
        Index("ix_business_identity", "name_normalized", "country", "city"),
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<Business id={self.id} name={self.name!r} source={self.source}>"


class WebsiteInspection(Base):
    __tablename__ = "website_inspections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)

    status: Mapped[str] = mapped_column(String(32), nullable=False)
    https_enabled: Mapped[Optional[bool]] = mapped_column(Boolean)
    mobile_indicators: Mapped[Optional[bool]] = mapped_column(Boolean)
    contact_page_found: Mapped[Optional[bool]] = mapped_column(Boolean)
    booking_found: Mapped[Optional[bool]] = mapped_column(Boolean)
    ordering_found: Mapped[Optional[bool]] = mapped_column(Boolean)
    ecommerce_found: Mapped[Optional[bool]] = mapped_column(Boolean)
    broken_links: Mapped[Optional[int]] = mapped_column(Integer)
    inspection_details: Mapped[Optional[str]] = mapped_column(Text)
    inspected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    business: Mapped["Business"] = relationship(back_populates="inspections")


class Opportunity(Base):
    __tablename__ = "opportunities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)

    category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[Optional[str]] = mapped_column(Text)
    source_url: Mapped[Optional[str]] = mapped_column(String(2048))
    confidence: Mapped[str] = mapped_column(String(16), default="uncertain", nullable=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    business: Mapped["Business"] = relationship(back_populates="opportunities")


class LeadScore(Base):
    __tablename__ = "lead_scores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)

    score: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    priority: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    explanation: Mapped[Optional[str]] = mapped_column(Text)
    calculated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    business: Mapped["Business"] = relationship(back_populates="scores")


class DiscoveryJob(Base):
    __tablename__ = "discovery_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    country: Mapped[str] = mapped_column(String(2), nullable=False, index=True)
    region_key: Mapped[str] = mapped_column(String(32), nullable=False)
    region_name: Mapped[Optional[str]] = mapped_column(String(255))
    area_field: Mapped[str] = mapped_column(String(32), nullable=False)
    area_code: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str] = mapped_column(String(128), nullable=False, index=True)

    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_run: Mapped[Optional[datetime]] = mapped_column(DateTime)
    next_run: Mapped[Optional[datetime]] = mapped_column(DateTime, index=True)
    error: Mapped[Optional[str]] = mapped_column(Text)
    businesses_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("source", "region_key", "category", name="uq_discovery_job_area_category"),
        Index("ix_discovery_job_due", "status", "next_run"),
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<DiscoveryJob {self.region_key}/{self.category} status={self.status}>"


class LeadActivity(Base):
    __tablename__ = "lead_activities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)

    activity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    business: Mapped["Business"] = relationship(back_populates="activities")


OUTREACH_EMAIL = "email"
OUTREACH_INSTAGRAM = "instagram"
OUTREACH_FACEBOOK = "facebook"
OUTREACH_CHANNELS: tuple[str, ...] = (OUTREACH_INSTAGRAM, OUTREACH_EMAIL, OUTREACH_FACEBOOK)

OUTREACH_SENT = "sent"
OUTREACH_COPIED = "copied"
OUTREACH_FAILED = "failed"


class OutreachMessage(Base):
    """One message the user sent (or copied) for a business."""

    __tablename__ = "outreach_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    business_id: Mapped[int] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )

    channel: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    contact: Mapped[Optional[str]] = mapped_column(String(512))
    subject: Mapped[Optional[str]] = mapped_column(String(512))
    body: Mapped[Optional[str]] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default=OUTREACH_SENT, nullable=False, index=True)
    detail: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    business: Mapped["Business"] = relationship(back_populates="outreach_messages")


RUN_STATUS_RUNNING = "running"
RUN_STATUS_SUCCEEDED = "succeeded"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_SKIPPED = "skipped"
RUN_STATUS_INTERRUPTED = "interrupted"

RUN_TRIGGER_SCHEDULED = "scheduled"
RUN_TRIGGER_MANUAL = "manual"

TASK_DISCOVERY = "discovery"
TASK_INSPECTION = "inspection"
TASK_PIPELINE = "pipeline"


class SchedulerRun(Base):
    """One execution of a background task (scheduled or manual)."""

    __tablename__ = "scheduler_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    trigger: Mapped[str] = mapped_column(String(16), default=RUN_TRIGGER_SCHEDULED, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default=RUN_STATUS_RUNNING, nullable=False, index=True)

    summary: Mapped[Optional[str]] = mapped_column(Text)
    error: Mapped[Optional[str]] = mapped_column(Text)
    details: Mapped[Optional[str]] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    __table_args__ = (Index("ix_scheduler_run_task_started", "task", "started_at"),)

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<SchedulerRun id={self.id} task={self.task} status={self.status}>"


class UserSettings(Base):
    __tablename__ = "user_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    value: Mapped[Optional[str]] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class JobStatus:
    """Discovery job states."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"

    ALL = (PENDING, RUNNING, DONE, FAILED)
