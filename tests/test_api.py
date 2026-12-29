import json
from collections.abc import AsyncIterator

import httpx
import pytest
from conftest import book, make_settings

from receptionist.api.main import create_app
from receptionist.container import Container
from receptionist.models import Slot

STAFF = {"Authorization": "Bearer test-token"}


@pytest.fixture
async def api(container: Container) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(make_settings())
    app.state.container = container
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        yield client


async def test_chat_streams_sentences(api: httpx.AsyncClient) -> None:
    created = (await api.post("/api/conversations")).json()
    assert "süni intellekt" in created["greeting"]
    response = await api.post(
        f"/api/conversations/{created['id']}/messages", json={"text": "Parkinq var?"}
    )
    lines = [json.loads(line)["sentence"] for line in response.text.splitlines()]
    assert len(lines) == 2 and "parkinq" in lines[0]


async def test_message_validation(api: httpx.AsyncClient) -> None:
    conversation = (await api.post("/api/conversations")).json()["id"]
    url = f"/api/conversations/{conversation}/messages"
    assert (await api.post(url, json={"text": ""})).status_code == 422
    assert (await api.post(url, json={"text": "a" * 501})).status_code == 422
    unknown = "/api/conversations/00000000-0000-0000-0000-000000000000/messages"
    assert (await api.post(unknown, json={"text": "Salam"})).status_code == 404


async def test_status_names_missing_voice_settings(api: httpx.AsyncClient) -> None:
    status = (await api.get("/api/status")).json()
    assert status["llm_is_ai"] is False
    assert "SONIOX_API_KEY" in status["voice_missing"]
    assert (await api.post("/api/voice/sessions")).status_code == 503


async def test_staff_endpoints_need_the_token(api: httpx.AsyncClient) -> None:
    assert (await api.get("/api/staff/overview")).status_code == 401
    assert (
        await api.get("/api/staff/overview", headers={"Authorization": "Bearer wrong"})
    ).status_code == 401
    assert (await api.get("/api/staff/overview", headers=STAFF)).status_code == 200


async def test_staff_can_resolve_and_cancel(
    api: httpx.AsyncClient, container: Container, slot: Slot
) -> None:
    made = await book(container, slot)
    handoff = await container.handoffs.create("request", "Zəng edin", phone="+994501112233")
    overview = (await api.get("/api/staff/overview", headers=STAFF)).json()
    assert overview["appointments"][0]["code"] == made.code
    assert (
        await api.post(f"/api/staff/handoffs/{handoff}/resolve", headers=STAFF)
    ).status_code == 204
    assert (await api.post("/api/staff/handoffs/999999/resolve", headers=STAFF)).status_code == 404
    cancelled = await api.post(f"/api/staff/appointments/{made.code}/cancel", headers=STAFF)
    assert cancelled.json()["status"] == "cancelled"
    assert (
        await api.post("/api/staff/appointments/000000/cancel", headers=STAFF)
    ).status_code == 409


@pytest.mark.parametrize("path", ["/", "/staff", "/health", "/api/clinic", "/static/app.js"])
async def test_pages_load(api: httpx.AsyncClient, path: str) -> None:
    assert (await api.get(path)).status_code == 200
