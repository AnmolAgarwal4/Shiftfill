"""Call-off parser: tool-use loop that finds which visit a message is about. See SPEC 7a.

The model calls find_visits / get_caregiver_by_phone and finishes with submit_parse.
Code, not the model, then decides whether the parse is trusted:
- every tool call's arguments are validated with Pydantic; one corrective retry, then fail
- the chosen visit_id must be one find_visits actually returned (no invented ids)
- the chosen visit's caregiver must match the sender's phone, if we know it
- confidence < threshold, or any ambiguity -> NEEDS_CONFIRMATION
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.agent.llm_client import LLM, EventSink, emit

PROMPT = (Path(__file__).parent / "prompts" / "parser.md").read_text()
MAX_STEPS = 6
MAX_CORRECTIONS = 1


class FindVisitsArgs(BaseModel):
    caregiver_name: str | None = None
    client_name: str | None = None
    date: str | None = Field(default=None, description="YYYY-MM-DD in the agency timezone")
    time_hint: str | None = Field(default=None, description='e.g. "9am", "14:30", "morning"')

    @field_validator("date")
    @classmethod
    def _iso_date(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return None
        datetime.strptime(v, "%Y-%m-%d")
        return v


class GetCaregiverArgs(BaseModel):
    phone: str


class ParseResult(BaseModel):
    is_call_off: bool = True
    visit_id: int | None = None
    caregiver_id: int | None = None
    reason: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    ambiguities: list[str] = Field(default_factory=list)


TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "find_visits",
            "description": "Search scheduled visits. Filters optional; names fuzzy-matched.",
            "parameters": FindVisitsArgs.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_caregiver_by_phone",
            "description": "Look up the caregiver who owns a phone number.",
            "parameters": GetCaregiverArgs.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_parse",
            "description": "Submit the final answer. Call exactly once, at the end.",
            "parameters": ParseResult.model_json_schema(),
        },
    },
]

ARG_MODELS: dict[str, type[BaseModel]] = {
    "find_visits": FindVisitsArgs,
    "get_caregiver_by_phone": GetCaregiverArgs,
    "submit_parse": ParseResult,
}


class ParserTools(Protocol):
    async def find_visits(self, args: FindVisitsArgs) -> list[dict[str, Any]]: ...

    async def get_caregiver_by_phone(self, phone: str) -> dict[str, Any] | None: ...


class ParserFailed(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class ParseOutcome:
    result: ParseResult
    needs_confirmation: bool
    review_reasons: list[str] = field(default_factory=list)
    candidate_visits: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: int = 0
    corrections: int = 0


def _user_message(message: str, now: datetime, tz: str, from_phone: str | None) -> str:
    local = now.astimezone(ZoneInfo(tz))
    lines = [
        f"Current time: {local.strftime('%A %Y-%m-%d %H:%M')} ({tz})",
        f"Message source: {'SMS from ' + from_phone if from_phone else 'forwarded by coordinator'}",
        "Message:",
        message,
    ]
    return "\n".join(lines)


async def parse_calloff(
    llm: LLM,
    tools: ParserTools,
    message: str,
    now: datetime,
    tz: str,
    *,
    from_phone: str | None = None,
    threshold: float = 0.8,
    sink: EventSink | None = None,
) -> ParseOutcome:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": _user_message(message, now, tz, from_phone)},
    ]
    seen: dict[int, dict[str, Any]] = {}  # visit_id -> row returned by find_visits
    sender: dict[str, Any] | None = None
    corrections = 0
    calls = 0

    def correct(reason: str) -> None:
        nonlocal corrections
        corrections += 1
        if corrections > MAX_CORRECTIONS:
            raise ParserFailed(f"INVALID_MODEL_OUTPUT: {reason}")

    for _ in range(MAX_STEPS):
        result = await llm.chat(
            task="parser", step="parse", messages=messages, tools=TOOLS, sink=sink
        )
        calls += 1
        messages.append(result.assistant_message())

        if not result.tool_calls:
            correct("no tool call")
            messages.append(
                {
                    "role": "user",
                    "content": "You must use the tools. Call find_visits, then submit_parse.",
                }
            )
            continue

        final: ParseResult | None = None
        for tc in result.tool_calls:
            model_cls = ARG_MODELS.get(tc.name)
            if model_cls is None:
                correct(f"unknown tool {tc.name}")
                messages.append(_tool_msg(tc.id, {"error": f"Unknown tool {tc.name}."}))
                continue
            try:
                args = model_cls.model_validate(json.loads(tc.arguments or "{}"))
            except (json.JSONDecodeError, ValidationError) as e:
                correct(f"bad args for {tc.name}")
                await emit(sink, "parse:invalid_args", input=tc.arguments, output=str(e)[:500])
                messages.append(
                    _tool_msg(tc.id, {"error": f"Invalid arguments: {_short(e)}. Fix and retry."})
                )
                continue

            if isinstance(args, FindVisitsArgs):
                rows = await tools.find_visits(args)
                for r in rows:
                    seen[r["visit_id"]] = r
                await emit(sink, "tool:find_visits", input=args.model_dump(), output=rows)
                messages.append(_tool_msg(tc.id, {"visits": rows}))
            elif isinstance(args, GetCaregiverArgs):
                cg = await tools.get_caregiver_by_phone(args.phone)
                if from_phone and args.phone == from_phone:
                    sender = cg
                await emit(sink, "tool:get_caregiver_by_phone", input=args.phone, output=cg)
                messages.append(_tool_msg(tc.id, {"caregiver": cg}))
            elif isinstance(args, ParseResult):
                final = args
                messages.append(_tool_msg(tc.id, {"ok": True}))

        if final is not None:
            if from_phone and sender is None:
                sender = await tools.get_caregiver_by_phone(from_phone)
            outcome = _review(final, seen, sender, threshold)
            outcome.llm_calls, outcome.corrections = calls, corrections
            await emit(
                sink,
                "parse:result",
                output={
                    "result": outcome.result.model_dump(),
                    "needs_confirmation": outcome.needs_confirmation,
                    "review_reasons": outcome.review_reasons,
                },
            )
            return outcome

    raise ParserFailed("NO_SUBMIT: model never called submit_parse")


def _review(
    r: ParseResult,
    seen: dict[int, dict[str, Any]],
    sender: dict[str, Any] | None,
    threshold: float,
) -> ParseOutcome:
    """Plain-code checks on the model's answer. Never guess: when unsure, ask a human."""
    reasons: list[str] = []
    result = r.model_copy(deep=True)

    if not result.is_call_off:
        reasons.append("not a call-off")
    if result.visit_id is None:
        reasons.append("no visit identified")
    elif result.visit_id not in seen:
        reasons.append(f"visit_id {result.visit_id} was not returned by find_visits")
        result.visit_id = None
    else:
        visit_cg = seen[result.visit_id].get("caregiver_id")
        if result.caregiver_id is None:
            result.caregiver_id = visit_cg
        elif visit_cg is not None and result.caregiver_id != visit_cg:
            reasons.append("caregiver does not match the visit")
        if sender is not None and visit_cg is not None and sender.get("id") != visit_cg:
            reasons.append("sender is not the caregiver on this visit")
    if result.confidence < threshold:
        reasons.append(f"confidence {result.confidence:.2f} < {threshold}")
    reasons.extend(f"ambiguity: {a}" for a in result.ambiguities)

    candidates = list(seen.values())
    return ParseOutcome(
        result=result,
        needs_confirmation=bool(reasons),
        review_reasons=reasons,
        candidate_visits=candidates,
    )


def _tool_msg(call_id: str, payload: Any) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(payload, default=str)}


def _short(e: Exception) -> str:
    if isinstance(e, ValidationError):
        return "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:3])
    return str(e)[:200]
