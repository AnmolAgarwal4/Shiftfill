"""Offer drafter: writes the SMS. Every draft is checked by plain code. See SPEC 7b.

If the model's draft breaks a rule twice (or the model is down), we fall back to a
fixed template. The template always passes the checks, so an offer can always go out.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from app.agent.draft_rules import MAX_SMS_CHARS, check_draft
from app.agent.llm_client import LLM, EventSink, LLMUnavailable, emit

PROMPT = (Path(__file__).parent / "prompts" / "drafter.md").read_text()

# Skills -> phrases that are safe in an SMS (no diagnosis). Unknown skills are dropped.
SAFE_NEEDS = {
    "hoyer_lift": "Hoyer lift transfers",
    "bathing": "bathing help",
    "dementia": "memory support experience",
    "meal_prep": "meal prep",
    "mobility": "mobility help",
    "companionship": "companionship",
    "transfers": "transfers",
    "light_housekeeping": "light housekeeping",
    "feeding": "help at mealtimes",
    "hindi": "Hindi speaker",
}


class DraftInput(BaseModel):
    caregiver_first_name: str
    client_short_name: str  # "Asha R."
    date_str: str  # "Tue Jan 6"
    time_str: str  # "9:00 AM-1:00 PM"
    area: str
    needs: list[str]
    # Used only for checking, never sent to the model:
    forbidden_names: list[str] = []
    forbidden_phrases: list[str] = []


@dataclass
class DraftOutcome:
    text: str
    used_fallback: bool
    attempts: int
    problems: list[str] = field(default_factory=list)


def safe_needs(skills: list[str]) -> list[str]:
    return [SAFE_NEEDS[s] for s in skills if s in SAFE_NEEDS]


def template(inp: DraftInput) -> str:
    needs = f" Needs: {', '.join(inp.needs)}." if inp.needs else ""
    text = (
        f"Hi {inp.caregiver_first_name}, open shift: {inp.client_short_name} in {inp.area}, "
        f"{inp.date_str} {inp.time_str}.{needs} Reply YES to take it or NO to pass."
    )
    if len(text) > MAX_SMS_CHARS:
        text = (
            f"Hi {inp.caregiver_first_name}, open shift in {inp.area}, {inp.date_str} "
            f"{inp.time_str}. Reply YES to take it or NO to pass."
        )
    return text


async def draft_offer(
    llm: LLM, inp: DraftInput, sink: EventSink | None = None, *, skip_llm: bool = False
) -> DraftOutcome:
    """Draft one SMS. skip_llm: the model already failed in this batch, use the template."""
    if skip_llm:
        fallback = template(inp)
        await emit(sink, "draft:template_llm_down", output={"text": fallback})
        return DraftOutcome(
            text=fallback, used_fallback=True, attempts=0, problems=["llm_unavailable"]
        )
    facts = (
        f"Caregiver first name: {inp.caregiver_first_name}\n"
        f"Client: {inp.client_short_name}\n"
        f"Date: {inp.date_str}\nTime: {inp.time_str}\nArea: {inp.area}\n"
        f"Needs: {', '.join(inp.needs) or 'none'}"
    )
    messages = [{"role": "system", "content": PROMPT}, {"role": "user", "content": facts}]
    problems: list[str] = []
    attempts = 0
    for _ in range(2):
        attempts += 1
        try:
            res = await llm.chat(
                task="drafter", step="draft", messages=messages, sink=sink, temperature=0.3
            )
        except LLMUnavailable as e:
            problems = [f"llm_unavailable: {e}"]
            break
        text = (res.content or "").strip().strip('"').strip()
        problems = check_draft(text, inp.forbidden_names, inp.forbidden_phrases)
        if not problems:
            return DraftOutcome(text=text, used_fallback=False, attempts=attempts)
        await emit(sink, "draft:rejected", input=text, output=problems)
        messages += [
            {"role": "assistant", "content": text},
            {"role": "user", "content": f"That draft breaks these rules: {problems}. Rewrite it."},
        ]
    fallback = template(inp)
    await emit(sink, "draft:fallback_template", output={"text": fallback, "problems": problems})
    return DraftOutcome(text=fallback, used_fallback=True, attempts=attempts, problems=problems)
