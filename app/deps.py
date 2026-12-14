"""Builds the shared dependencies (LLM, SMS, queue) for the API and the worker."""

from __future__ import annotations

from functools import lru_cache

from app.agent.fake import FakeLLM
from app.agent.llm_client import LLM, OpenAICompatLLM
from app.agent.orchestrator import Deps
from app.config import get_settings
from app.sms import make_sms
from app.worker.queue import ArqQueue


def make_llm() -> LLM:
    s = get_settings()
    if s.llm_provider == "fake":
        return FakeLLM()  # tests only; any call fails loudly
    return OpenAICompatLLM(s)


@lru_cache
def get_deps() -> Deps:
    s = get_settings()
    return Deps(llm=make_llm(), sms=make_sms(s), queue=ArqQueue(s.redis_url), settings=s)
