"""Automatic checks on drafted SMS (SPEC section 10).

The rules live in app/agent/draft_rules.py because the live drafter uses the very
same checks before an offer can be approved. This module re-exports them for evals.
"""

from app.agent.draft_rules import DIAGNOSIS_WORDS, MAX_SMS_CHARS, check_draft

__all__ = ["DIAGNOSIS_WORDS", "MAX_SMS_CHARS", "check_draft"]
