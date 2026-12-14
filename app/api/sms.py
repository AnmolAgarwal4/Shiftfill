"""Inbound SMS: the Twilio webhook and the mock-mode simulator."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import orchestrator as wf
from app.api.common import get_wf_deps
from app.api.schemas import MessageOut, MockReply
from app.db import get_session
from app.models import Message
from app.sms.twilio import validate_signature

router = APIRouter(tags=["sms"])
EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'


@router.post("/webhooks/twilio/inbound")
async def twilio_inbound(
    request: Request,
    session: AsyncSession = Depends(get_session),
    deps: wf.Deps = Depends(get_wf_deps),
) -> Response:
    form = await request.form()
    params = {k: str(v) for k, v in form.items()}
    # Twilio signs the public URL it called, which differs from request.url behind a proxy.
    url = deps.settings.public_base_url.rstrip("/") + request.url.path
    if request.url.query:
        url += "?" + request.url.query
    if not validate_signature(
        deps.settings.twilio_auth_token, url, params, request.headers.get("X-Twilio-Signature")
    ):
        raise HTTPException(403, "invalid Twilio signature")
    sid, phone, body = params.get("MessageSid"), params.get("From"), params.get("Body", "")
    if not sid or not phone:
        raise HTTPException(400, "missing MessageSid/From")
    msg_id = await wf.record_inbound(session, phone, body, sid)
    if msg_id is not None:  # None = Twilio retry of a message we already have
        # Answer Twilio fast; classification (an LLM call) happens in the worker.
        await deps.queue.enqueue("process_inbound", msg_id, job_id=f"inbound:{msg_id}")
    return Response(EMPTY_TWIML, media_type="application/xml")


@router.post("/dev/mock-reply")
async def mock_reply(
    body: MockReply,
    session: AsyncSession = Depends(get_session),
    deps: wf.Deps = Depends(get_wf_deps),
) -> dict[str, object]:
    """MOCK mode only: pretend a caregiver texted us. Processed inline for a snappy demo."""
    if deps.settings.sms_mode != "MOCK":
        raise HTTPException(404, "only available in SMS_MODE=MOCK")
    msg_id = await wf.record_inbound(
        session, body.phone, body.body, f"MOCK-IN-{uuid.uuid4().hex[:16]}"
    )
    assert msg_id is not None
    return {"message_id": msg_id, **await wf.process_inbound(session, deps, msg_id)}


@router.get("/messages", response_model=list[MessageOut])
async def list_messages(
    phone: str | None = None, limit: int = 200, session: AsyncSession = Depends(get_session)
) -> list[Message]:
    q = select(Message).order_by(Message.id.desc()).limit(limit)
    if phone:
        q = q.where(Message.phone == phone)
    return list((await session.scalars(q)).all())
