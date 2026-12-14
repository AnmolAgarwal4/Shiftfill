"""SQLAlchemy models. See docs/SPEC.md section 4."""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ARRAY,
    JSON,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, ExcludeConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JsonType = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


def _enum(e: type[enum.Enum], name: str) -> Enum:
    # Stored as VARCHAR + CHECK constraint: easy to extend with a migration.
    return Enum(
        e, name=name, native_enum=False, length=32, validate_strings=True, create_constraint=True
    )


class VisitStatus(enum.StrEnum):
    SCHEDULED = "SCHEDULED"
    OPEN = "OPEN"
    FILLED = "FILLED"
    IN_PROGRESS = "IN_PROGRESS"
    DONE = "DONE"
    CANCELLED = "CANCELLED"


class IncidentType(enum.StrEnum):
    CALL_OFF = "CALL_OFF"
    NO_SHOW = "NO_SHOW"


class IncidentSource(enum.StrEnum):
    COORDINATOR = "COORDINATOR"
    SMS = "SMS"
    MONITOR = "MONITOR"


class IncidentStatus(enum.StrEnum):
    RECEIVED = "RECEIVED"
    NEEDS_CONFIRMATION = "NEEDS_CONFIRMATION"
    SEARCHING = "SEARCHING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    OFFERING = "OFFERING"
    FILLED = "FILLED"
    ESCALATED = "ESCALATED"
    EXHAUSTED = "EXHAUSTED"


class OfferStatus(enum.StrEnum):
    DRAFT = "DRAFT"
    APPROVED = "APPROVED"
    SENT = "SENT"
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    COUNTERED = "COUNTERED"
    EXPIRED = "EXPIRED"
    SUPERSEDED = "SUPERSEDED"


class Direction(enum.StrEnum):
    IN = "IN"
    OUT = "OUT"


class Caregiver(Base):
    __tablename__ = "caregivers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(32), unique=True)
    language: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list)
    skills: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list)
    gender: Mapped[str] = mapped_column(String(16))
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    max_weekly_hours: Mapped[float] = mapped_column(Float, default=40.0)
    active: Mapped[bool] = mapped_column(default=True)


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(255))
    area: Mapped[str] = mapped_column(String(80), default="")  # neighbourhood, safe for SMS
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    language_pref: Mapped[str | None] = mapped_column(String(32), nullable=True)
    gender_pref: Mapped[str | None] = mapped_column(String(16), nullable=True)
    required_skills: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list)
    notes: Mapped[str] = mapped_column(Text, default="")


class Visit(Base):
    __tablename__ = "visits"
    __table_args__ = (
        # Guarantee #2 (docs/SPEC.md section 4): one caregiver can never hold two
        # overlapping live visits. Requires the btree_gist extension.
        ExcludeConstraint(
            ("caregiver_id", "="),
            (text("tstzrange(start_at, end_at)"), "&&"),
            name="visits_no_caregiver_overlap",
            using="gist",
            where="caregiver_id IS NOT NULL AND status <> 'CANCELLED'",
        ),
        CheckConstraint("end_at > start_at", name="visits_end_after_start"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    caregiver_id: Mapped[int | None] = mapped_column(
        ForeignKey("caregivers.id"), nullable=True, index=True
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[VisitStatus] = mapped_column(
        _enum(VisitStatus, "visit_status"), default=VisitStatus.SCHEDULED
    )
    clock_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)

    client: Mapped[Client] = relationship(lazy="raise")
    caregiver: Mapped[Caregiver | None] = relationship(lazy="raise")

    __mapper_args__ = {"version_id_col": version}

    @property
    def hours(self) -> float:
        return (self.end_at - self.start_at).total_seconds() / 3600


class ClientCaregiverHistory(Base):
    __tablename__ = "client_caregiver_history"

    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), primary_key=True)
    caregiver_id: Mapped[int] = mapped_column(ForeignKey("caregivers.id"), primary_key=True)
    visit_count: Mapped[int] = mapped_column(Integer, default=0)


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[IncidentType] = mapped_column(_enum(IncidentType, "incident_type"))
    raw_message: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[IncidentSource] = mapped_column(_enum(IncidentSource, "incident_source"))
    from_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    visit_id: Mapped[int | None] = mapped_column(ForeignKey("visits.id"), nullable=True)
    caregiver_id: Mapped[int | None] = mapped_column(ForeignKey("caregivers.id"), nullable=True)
    parsed_json: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[IncidentStatus] = mapped_column(
        _enum(IncidentStatus, "incident_status"), default=IncidentStatus.RECEIVED, index=True
    )
    escalation_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    current_batch: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (UniqueConstraint("incident_id", "caregiver_id", name="uq_offer_incident_cg"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"), index=True)
    visit_id: Mapped[int] = mapped_column(ForeignKey("visits.id"))
    caregiver_id: Mapped[int] = mapped_column(ForeignKey("caregivers.id"))
    rank: Mapped[int] = mapped_column(Integer)
    batch: Mapped[int] = mapped_column(Integer, default=1)
    score: Mapped[float] = mapped_column(Float)
    score_breakdown_json: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    draft_text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[OfferStatus] = mapped_column(
        _enum(OfferStatus, "offer_status"), default=OfferStatus.DRAFT, index=True
    )
    counter_time: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reply_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # QUESTION / UNCLEAR replies: offer stays SENT but a human must look at it.
    needs_review: Mapped[bool] = mapped_column(default=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[Direction] = mapped_column(_enum(Direction, "direction"))
    phone: Mapped[str] = mapped_column(String(32), index=True)
    body: Mapped[str] = mapped_column(Text)
    # Guarantee #3: a retried webhook can't be processed twice.
    provider_message_id: Mapped[str] = mapped_column(String(64), unique=True)
    offer_id: Mapped[int | None] = mapped_column(ForeignKey("offers.id"), nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentEvent(Base):
    __tablename__ = "agent_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int | None] = mapped_column(
        ForeignKey("incidents.id"), nullable=True, index=True
    )
    step: Mapped[str] = mapped_column(String(64))
    input_json: Mapped[Any] = mapped_column(JsonType, nullable=True)
    output_json: Mapped[Any] = mapped_column(JsonType, nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    est_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
