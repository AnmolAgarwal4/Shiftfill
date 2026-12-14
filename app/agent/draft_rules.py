"""Automatic privacy/format checks on drafted SMS. Plain code; used live and in evals."""

from __future__ import annotations

import re
from collections.abc import Iterable

MAX_SMS_CHARS = 320

# Words that reveal a diagnosis or condition. An SMS can be read by anyone holding the phone.
DIAGNOSIS_WORDS = {
    "dementia",
    "alzheimer",
    "alzheimers",
    "alzheimer's",
    "parkinson",
    "parkinsons",
    "diabetes",
    "diabetic",
    "cancer",
    "chemo",
    "stroke",
    "hiv",
    "aids",
    "copd",
    "chf",
    "heart failure",
    "dialysis",
    "hospice",
    "schizophrenia",
    "bipolar",
    "depression",
    "seizure",
    "epilepsy",
    "amputee",
    "paralysis",
    "paralyzed",
    "ms ",
    "multiple sclerosis",
    "als",
    "terminal",
    "wound",
    "catheter",
    "colostomy",
    "incontinence",
    "incontinent",
    "insulin",
    "medication",
    "meds",
}
ADDRESS_RE = re.compile(
    r"\b\d{1,5}\s+(?:[A-Z][a-z]+\s){0,3}(?:st|street|ave|avenue|rd|road|blvd|ln|lane|dr|drive|"
    r"ct|court|pl|place|way|pkwy|terrace)\b\.?",
    re.IGNORECASE,
)


def check_draft(
    text: str, forbidden_names: Iterable[str] = (), forbidden_phrases: Iterable[str] = ()
) -> list[str]:
    """Return the list of rules the draft breaks (empty = passes)."""
    problems: list[str] = []
    low = f" {text.lower()} "
    if not text.strip():
        return ["empty"]
    if len(text) > MAX_SMS_CHARS:
        problems.append(f"too_long:{len(text)}")
    if not re.search(r"\byes\b", low) or not re.search(r"\bno\b", low):
        problems.append("missing_yes_no")
    for w in DIAGNOSIS_WORDS:
        pattern = rf"\b{re.escape(w.strip())}\b"
        if re.search(pattern, low):
            problems.append(f"diagnosis_word:{w.strip()}")
    for name in forbidden_names:
        if name and re.search(rf"\b{re.escape(name.lower())}\b", low):
            problems.append(f"last_name:{name}")
    for phrase in forbidden_phrases:
        if phrase and phrase.lower() in low:
            problems.append(f"forbidden:{phrase}")
    if ADDRESS_RE.search(text):
        problems.append("street_address")
    return problems
