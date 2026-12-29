"""Tests run against a real PostgreSQL database, because the overlap rules live there."""

import os
from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import UUID

import asyncpg
import pytest

from receptionist.agent.llm import LLMEvent, LLMRequest
from receptionist.config import PROJECT_ROOT, Settings
from receptionist.container import Container, build_container
from receptionist.db import migrate
from receptionist.models import Slot
from receptionist.seed import seed_clinic

TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL", "postgresql://receptionist:receptionist@localhost:5432/receptionist_test"
)


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": TEST_DATABASE_URL,
        "llm_provider": "offline",
        "embedding_provider": "none",
        "staff_token": "test-token",
        "data_dir": PROJECT_ROOT / "data",
    }
    return Settings(_env_file=None, **{**values, **overrides})  # type: ignore[arg-type]


@pytest.fixture(scope="session")
async def container() -> AsyncIterator[Container]:
    async with build_container(make_settings()) as c:
        await c.pool.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        await migrate(c.pool)
        await seed_clinic(c.pool, c.settings.data_dir)
        yield c


@pytest.fixture(autouse=True)
async def clean_tables(request: pytest.FixtureRequest) -> None:
    if "container" in request.fixturenames:
        pool: asyncpg.Pool = request.getfixturevalue("container").pool
        await pool.execute(
            "TRUNCATE appointments, patients, conversations, handoffs, unanswered_questions, time_off CASCADE"
        )


@pytest.fixture
async def slot(container: Container) -> Slot:
    """A cleaning slot with Dr. Aysel at least two days ahead."""
    first = container.availability.now().date() + timedelta(days=2)
    slots = await container.availability.find_slots(
        "cleaning", first, first + timedelta(days=10), "aysel-mammadova"
    )
    return slots[0]


async def talk(container: Container, conversation_id: UUID, *messages: str) -> str:
    """Send messages in order and return the reply to the last one."""
    reply = ""
    for message in messages:
        reply = " ".join([s async for s in container.brain.respond(conversation_id, message)])
    return reply


async def book(
    container: Container, slot: Slot, name: str = "Leyla Həsənova", phone: str = "0501112233"
):  # noqa: ANN201
    return await container.appointments.book(
        service_id="cleaning",
        doctor_id=slot.doctor_id,
        starts_at=slot.starts_at,
        patient_name=name,
        phone=phone,
    )


class ScriptedLLM:
    """Replays prepared events, one list per model call, and records the requests."""

    name = "scripted"

    def __init__(self, *steps: list[LLMEvent] | Exception) -> None:
        self.steps = list(steps)
        self.requests: list[LLMRequest] = []

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        self.requests.append(request)
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        for event in step:
            yield event
