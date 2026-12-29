"""The Gemini client against a local server that speaks Gemini's streaming format."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
import uvicorn
from conftest import make_settings
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from receptionist.agent.llm import (
    ChatTurn,
    GeminiClient,
    LLMError,
    LLMRequest,
    TextDelta,
    ToolCalls,
    ToolExchange,
)
from receptionist.container import Container


class FakeGemini:
    def __init__(self) -> None:
        self.replies: list[Any] = []
        self.requests: list[dict[str, Any]] = []
        self.models: list[str] = []
        self.url = ""


@pytest.fixture
async def gemini() -> AsyncIterator[FakeGemini]:
    fake, app = FakeGemini(), FastAPI()

    @app.post("/{version}/models/{call}")
    async def generate(version: str, call: str, request: Request) -> Any:
        fake.requests.append(await request.json())
        fake.models.append(call.split(":")[0])
        reply = fake.replies.pop(0)
        if isinstance(reply, int):
            return JSONResponse(
                {"error": {"code": reply, "message": "failure", "status": "ERR"}}, reply
            )
        if reply == "hang":
            await asyncio.sleep(3)
        lines = [
            "data: "
            + json.dumps({"candidates": [{"content": {"role": "model", "parts": [p]}}]})
            + "\n\n"
            for p in reply
        ]
        return StreamingResponse(iter(lines), media_type="text/event-stream")

    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    fake.url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    yield fake
    server.should_exit = True
    await task


def client(fake: FakeGemini, **overrides: Any) -> GeminiClient:
    return GeminiClient(
        make_settings(
            gemini_api_key="test", gemini_base_url=fake.url, llm_timeout_seconds=1.0, **overrides
        )
    )


async def collect(c: GeminiClient, request: LLMRequest) -> list[Any]:
    return [e async for e in c.stream(request)]


async def test_text_tools_and_reasoning_signature_round_trip(
    gemini: FakeGemini, container: Container
) -> None:
    tools = container.brain._toolbox.specs
    call = {
        "functionCall": {"name": "get_service_price", "args": {"service_id": "xray"}},
        "thoughtSignature": "c2ln",
    }
    gemini.replies = [[{"text": "Bir saniyə. "}, call], [{"text": "25 "}, {"text": "manatdır."}]]
    history = [ChatTurn("assistant", "Salam!"), ChatTurn("user", "Rentgen neçəyədir?")]
    request = LLMRequest("sistem", history, tools=tools)

    text, calls = await collect(client(gemini), request)
    assert text == TextDelta("Bir saniyə. ")
    assert isinstance(calls, ToolCalls) and calls.calls[0].args == {"service_id": "xray"}

    sent = gemini.requests[0]
    assert sent["systemInstruction"]["parts"][0]["text"] == "sistem"
    assert [c["role"] for c in sent["contents"]] == ["user"]  # the leading greeting is dropped
    names = [f["name"] for f in sent["tools"][0]["functionDeclarations"]]
    assert "find_slots" in names and not any("confirm" in n for n in names)

    follow_up = LLMRequest("sistem", history, [ToolExchange(calls, [{"price": "25 manat"}])], tools)
    assert await collect(client(gemini), follow_up) == [TextDelta("25 "), TextDelta("manatdır.")]
    contents = gemini.requests[1]["contents"]
    assert contents[1]["parts"][0]["thoughtSignature"] == "c2ln"
    assert contents[2]["parts"][0]["functionResponse"]["response"] == {"price": "25 manat"}


async def test_overload_retries_with_the_fallback_model(gemini: FakeGemini) -> None:
    gemini.replies = [503, [{"text": "Salam!"}]]
    events = await collect(
        client(gemini, gemini_fallback_model="backup"), LLMRequest("s", [ChatTurn("user", "a")])
    )
    assert events == [TextDelta("Salam!")]
    assert gemini.models == ["gemini-3.8-flash", "backup"]


async def test_bad_key_fails_without_retry(gemini: FakeGemini) -> None:
    gemini.replies = [400]
    with pytest.raises(LLMError):
        await collect(client(gemini), LLMRequest("s", [ChatTurn("user", "a")]))
    assert len(gemini.requests) == 1


async def test_slow_model_times_out(gemini: FakeGemini) -> None:
    gemini.replies = ["hang", "hang"]
    with pytest.raises(LLMError):
        await collect(client(gemini), LLMRequest("s", [ChatTurn("user", "a")]))


async def test_unreachable_service_is_reported_as_model_failure(gemini: FakeGemini) -> None:
    gemini.url = "http://127.0.0.1:9"
    with pytest.raises(LLMError):
        await collect(client(gemini), LLMRequest("s", [ChatTurn("user", "a")]))
