"""FakeLLM: a scripted stand-in so unit tests never call a real model."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from app.agent.llm_client import EventSink, LLMResult, LLMUnavailable, Task, ToolCall, emit

Responder = Callable[[Task, list[dict[str, Any]], list[dict[str, Any]] | None], LLMResult]


def tool_call(name: str, args: dict[str, Any] | str, call_id: str | None = None) -> LLMResult:
    raw = args if isinstance(args, str) else json.dumps(args)
    return LLMResult(content=None, tool_calls=[ToolCall(call_id or f"call_{name}", name, raw)])


def text(content: str) -> LLMResult:
    return LLMResult(content=content)


class FakeLLM:
    """Returns scripted results, per task, in order. Records every call it receives.

    script: {"parser": [result, ...], "drafter": [...]} or a responder function.
    A scripted LLMUnavailable instance is raised instead of returned.
    """

    provider = "fake"

    def __init__(
        self,
        script: dict[str, list[LLMResult | Exception]] | None = None,
        responder: Responder | None = None,
    ) -> None:
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.responder = responder
        self.calls: list[dict[str, Any]] = []

    def model_for(self, task: Task) -> str:
        return f"fake-{task}"

    async def chat(
        self,
        *,
        task: Task,
        step: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
        sink: EventSink | None = None,
    ) -> LLMResult:
        self.calls.append({"task": task, "step": step, "messages": list(messages), "tools": tools})
        if self.responder is not None:
            result = self.responder(task, messages, tools)
        else:
            queue = self.script.get(task)
            if not queue:
                raise AssertionError(f"FakeLLM: no scripted response left for task {task!r}")
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            result = item
        result.model = result.model or self.model_for(task)
        result.provider = "fake"
        result.tokens_in = (
            result.tokens_in or sum(len(str(m.get("content", ""))) for m in messages) // 4
        )
        result.tokens_out = result.tokens_out or len(result.content or "") // 4 + 10
        await emit(
            sink,
            step,
            input={"messages": messages},
            output={"content": result.content, "tool_calls": [t.name for t in result.tool_calls]},
            result=result,
        )
        return result


def unavailable() -> LLMUnavailable:
    return LLMUnavailable("fake: model down")
