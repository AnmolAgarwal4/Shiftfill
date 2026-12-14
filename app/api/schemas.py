"""Request/response models."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class IncidentCreate(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class ConfirmBody(BaseModel):
    visit_id: int


class ApproveBody(BaseModel):
    edits: dict[int, str] = Field(default_factory=dict, description="offer_id -> new SMS text")
    offer_ids: list[int] | None = Field(default=None, description="approve only these")


class ResolveCounterBody(BaseModel):
    accept: bool
    new_start_at: datetime | None = None
    new_end_at: datetime | None = None


class MockReply(BaseModel):
    phone: str
    body: str = Field(min_length=1, max_length=1600)


class OfferOut(ORM):
    id: int
    incident_id: int
    visit_id: int
    caregiver_id: int
    caregiver_name: str | None = None
    caregiver_phone: str | None = None
    rank: int
    batch: int
    score: float
    score_breakdown_json: dict[str, Any]
    draft_text: str
    status: str
    counter_time: str | None
    reply_summary: str | None
    needs_review: bool
    sent_at: datetime | None
    expires_at: datetime | None
    responded_at: datetime | None


class EventOut(ORM):
    id: int
    step: str
    input_json: Any
    output_json: Any
    model: str | None
    provider: str | None
    tokens_in: int
    tokens_out: int
    latency_ms: int
    est_cost_usd: float
    created_at: datetime


class VisitOut(ORM):
    id: int
    client_id: int
    client_name: str | None = None
    caregiver_id: int | None
    caregiver_name: str | None = None
    start_at: datetime
    end_at: datetime
    status: str
    clock_in_at: datetime | None


class IncidentOut(ORM):
    id: int
    type: str
    source: str
    raw_message: str
    from_phone: str | None
    visit_id: int | None
    caregiver_id: int | None
    parsed_json: dict[str, Any] | None
    confidence: float | None
    status: str
    escalation_reason: str | None
    current_batch: int
    created_at: datetime
    updated_at: datetime
    needs_attention: bool = False


class IncidentDetail(IncidentOut):
    visit: VisitOut | None = None
    offers: list[OfferOut] = []
    events: list[EventOut] = []
    tokens_total: int = 0
    llm_calls: int = 0


class MessageOut(ORM):
    id: int
    direction: str
    phone: str
    body: str
    offer_id: int | None
    created_at: datetime
