"""Language model interface and the Gemini implementation."""

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from google import genai
from google.genai import errors, types

from receptionist.agent.tools import ToolSpec
from receptionist.config import Settings, secret
from receptionist.models import Doctor, Service

log = logging.getLogger(__name__)


class LLMError(Exception):
    """The language model could not produce a reply."""


@dataclass(frozen=True)
class ChatTurn:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCalls:
    calls: list[ToolCall]
    raw: Any = None  # provider message, returned unchanged so reasoning signatures survive


@dataclass(frozen=True)
class ToolExchange:
    request: ToolCalls
    results: list[dict[str, Any]]


@dataclass(frozen=True)
class LLMRequest:
    system: str
    history: list[ChatTurn]
    exchanges: list[ToolExchange] = field(default_factory=list)
    tools: list[ToolSpec] = field(default_factory=list)
    services: list[Service] = field(default_factory=list)
    doctors: list[Doctor] = field(default_factory=list)
    now: datetime | None = None


LLMEvent = TextDelta | ToolCalls


class LLMClient(Protocol):
    name: str

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]: ...


class GeminiClient:
    """Streams Gemini replies. Retries once before any text was produced, then gives up."""

    def __init__(self, settings: Settings) -> None:
        self.name = settings.gemini_model
        self._settings = settings
        options = types.HttpOptions(timeout=int(settings.llm_timeout_seconds * 1000))
        if settings.gemini_base_url:
            options.base_url = settings.gemini_base_url
        self._client = genai.Client(api_key=secret(settings.gemini_api_key), http_options=options)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        models = [
            self._settings.gemini_model,
            self._settings.gemini_fallback_model or self._settings.gemini_model,
        ]
        for attempt, model in enumerate(models):
            started = False
            try:
                async for event in self._stream_once(model, request):
                    started = True
                    yield event
                return
            except (
                Exception
            ) as exc:  # the SDK's transport library, and so its error types, can change
                status = getattr(exc, "code", None)
                retryable = not isinstance(exc, errors.ClientError) or status in (408, 429)
                log.warning(
                    "gemini request failed",
                    extra={"model": model, "status": status, "error": type(exc).__name__},
                )
                if started or not retryable or attempt == len(models) - 1:
                    raise LLMError(str(exc)) from exc
                await asyncio.sleep(0.4)

    async def _stream_once(self, model: str, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        level = self._settings.gemini_thinking_level
        config = types.GenerateContentConfig(
            system_instruction=request.system,
            tools=[types.Tool(function_declarations=[_declaration(t) for t in request.tools])],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel(level.upper()))
            if level
            else None,
        )
        call_parts: list[types.Part] = []
        async with asyncio.timeout(self._settings.llm_timeout_seconds):
            stream = await self._client.aio.models.generate_content_stream(
                model=model, contents=_contents(request), config=config
            )
            async for chunk in stream:
                candidate = chunk.candidates[0] if chunk.candidates else None
                for part in (
                    (candidate.content.parts or []) if candidate and candidate.content else []
                ):
                    if part.function_call:
                        call_parts.append(part)
                    elif part.text and not part.thought:
                        yield TextDelta(part.text)
        if call_parts:
            calls = [
                ToolCall(p.function_call.name or "", dict(p.function_call.args or {}))
                for p in call_parts
                if p.function_call
            ]
            yield ToolCalls(calls, raw=types.Content(role="model", parts=call_parts))


def _declaration(tool: ToolSpec) -> types.FunctionDeclaration:
    return types.FunctionDeclaration(
        name=tool.name,
        description=tool.description,
        parameters_json_schema=tool.args.model_json_schema(),
    )


def _contents(request: LLMRequest) -> list[types.Content]:
    turns = list(request.history)
    while turns and turns[0].role == "assistant":  # a Gemini conversation starts with the user
        turns.pop(0)
    contents = [
        types.Content(role="user" if t.role == "user" else "model", parts=[types.Part(text=t.text)])
        for t in turns
    ]
    for exchange in request.exchanges:
        contents.append(exchange.request.raw)
        parts = []
        for call, part, result in zip(
            exchange.request.calls, exchange.request.raw.parts, exchange.results, strict=True
        ):
            response = types.FunctionResponse(name=call.name, response=result)
            if part.function_call and part.function_call.id:
                response.id = part.function_call.id
            parts.append(types.Part(function_response=response))
        contents.append(types.Content(role="user", parts=parts))
    return contents


def create_llm(settings: Settings) -> LLMClient:
    if settings.resolved_llm == "gemini":
        return GeminiClient(settings)
    from receptionist.agent.offline import OfflineRules

    log.warning(
        "no Gemini key configured, using scripted offline rules instead of a language model"
    )
    return OfflineRules()
