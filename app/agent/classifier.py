"""Reply classifier. See SPEC 7c. Only ACCEPT can trigger the accept transaction."""

from __future__ import annotations

import json
import re
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ValidationError

from app.agent.llm_client import LLM, EventSink, LLMUnavailable, emit

PROMPT = (Path(__file__).parent / "prompts" / "classifier.md").read_text()


class Intent(StrEnum):
    ACCEPT = "ACCEPT"
    DECLINE = "DECLINE"
    COUNTER = "COUNTER"
    QUESTION = "QUESTION"
    UNCLEAR = "UNCLEAR"


class Classification(BaseModel):
    intent: Intent
    counter_time: str | None = None
    summary: str = ""
    source: str = "llm"  # llm | shortcut | fallback


# Exact, whole-message replies only. Anything longer goes to the model.
# Saves tokens/latency on the most common replies; "yes but 10am" is not a shortcut.
SHORTCUTS: dict[str, Intent] = {
    **{
        w: Intent.ACCEPT
        for w in (
            "yes",
            "y",
            "yep",
            "yeah",
            "yes please",
            "ok",
            "okay",
            "sure",
            "haan",
            "ha",
            "👍",
            "yes!",
            "confirm",
            "confirmed",
        )
    },
    **{
        w: Intent.DECLINE
        for w in (
            "no",
            "n",
            "nope",
            "no thanks",
            "nahi",
            "na",
            "pass",
            "cant",
            "can't",
            "cannot",
            "👎",
        )
    },
}


def _normalize(reply: str) -> str:
    return re.sub(r"[\s.!]+$", "", reply.strip().lower())


def shortcut(reply: str) -> Intent | None:
    return SHORTCUTS.get(_normalize(reply)) or SHORTCUTS.get(reply.strip())


async def classify_reply(
    llm: LLM,
    offer_summary: str,
    reply: str,
    sink: EventSink | None = None,
    use_shortcuts: bool = True,
) -> Classification:
    if use_shortcuts and (hit := shortcut(reply)) is not None:
        c = Classification(intent=hit, summary=reply.strip()[:80], source="shortcut")
        await emit(sink, "classify:shortcut", input=reply, output=c.model_dump())
        return c

    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": f"Offer: {offer_summary}\nReply: {reply}"},
    ]
    for _ in range(2):
        try:
            res = await llm.chat(
                task="classifier", step="classify", messages=messages, json_mode=True, sink=sink
            )
        except LLMUnavailable as e:
            c = Classification(
                intent=Intent.UNCLEAR, summary=f"LLM unavailable: {e}"[:200], source="fallback"
            )
            await emit(sink, "classify:fallback", output=c.model_dump())
            return c
        raw = res.content or ""
        try:
            data = json.loads(_strip_fences(raw))
            data["intent"] = str(data.get("intent", "")).upper()
            c = Classification.model_validate(data)
            if c.intent != Intent.COUNTER:
                c.counter_time = None
            return c
        except (json.JSONDecodeError, ValidationError, AttributeError, TypeError) as e:
            await emit(sink, "classify:invalid", input=raw, output=str(e)[:300])
            messages += [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": "Invalid. Reply with only the JSON object described."},
            ]
    # Never guess: an unreadable answer goes to a human.
    c = Classification(intent=Intent.UNCLEAR, summary="model output unreadable", source="fallback")
    await emit(sink, "classify:fallback", output=c.model_dump())
    return c


def _strip_fences(s: str) -> str:
    s = s.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    return s
