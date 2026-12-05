"""LLM access for the agents: an OpenAI-compatible chat model (Groq free tier by default),
a bounded tool-calling loop, then a structured output validated by Pydantic.

Tracing: set ``LANGSMITH_TRACING=true`` and ``LANGSMITH_API_KEY`` and every agent step,
tool call and model call is traced in LangSmith, with no code change.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any, TypeVar

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from tower.config import LlmSettings

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

MAX_TOOL_ROUNDS = 4


def chat_model(cfg: LlmSettings, fast: bool = False) -> ChatOpenAI:
    if cfg.api_key is None:
        raise ValueError("LLM api_key is not configured")
    return ChatOpenAI(
        model=cfg.fast_model if fast else cfg.model,
        api_key=cfg.api_key,
        base_url=cfg.base_url,
        temperature=cfg.temperature,
        timeout=cfg.timeout_s,
        max_retries=2,
    )


def run_agent(
    model: ChatOpenAI,
    system: str,
    context: dict[str, Any],
    tools: list[StructuredTool],
    output: type[T],
    on_tool: Callable[[str, dict[str, Any]], None] | None = None,
) -> tuple[T, list[dict[str, Any]]]:
    """Tool-calling loop (at most ``MAX_TOOL_ROUNDS`` rounds), then a structured answer.
    Returns the answer and the tool results, so callers can ground figures on them."""
    messages: list[BaseMessage] = [
        SystemMessage(system),
        HumanMessage("Contexte (JSON) :\n" + json.dumps(context, ensure_ascii=False, default=str)),
    ]
    results: list[dict[str, Any]] = []
    bound = model.bind_tools(tools) if tools else model
    by_name = {t.name: t for t in tools}
    for _ in range(MAX_TOOL_ROUNDS):
        reply = bound.invoke(messages)
        messages.append(reply)
        calls = reply.tool_calls if isinstance(reply, AIMessage) else []
        if not calls:
            break
        for call in calls:
            tool = by_name.get(call["name"])
            if tool is None:
                content: Any = {"error": f"unknown tool {call['name']}"}
            else:
                try:
                    content = tool.invoke(call["args"])
                except Exception as exc:  # a failing tool is reported to the model, not raised
                    content = {"error": str(exc)[:300]}
            if on_tool:
                on_tool(call["name"], call["args"])
            results.append({"tool": call["name"], "args": call["args"], "result": content})
            messages.append(
                ToolMessage(
                    json.dumps(content, ensure_ascii=False, default=str)[:6000], tool_call_id=call["id"]
                )
            )
    messages.append(
        HumanMessage("Rédige maintenant ta réponse finale structurée, en français, sans inventer de chiffre.")
    )
    structured = model.with_structured_output(output, method="function_calling")
    answer = structured.invoke(messages)
    if not isinstance(answer, output):
        answer = output.model_validate(answer)
    return answer, results
