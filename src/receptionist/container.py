"""Builds the application's services once, for the API, the voice worker, the CLI and tests."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import asyncpg

from receptionist.agent.brain import ReceptionistBrain
from receptionist.agent.llm import create_llm
from receptionist.agent.tools import Toolbox
from receptionist.config import Settings
from receptionist.db import create_pool
from receptionist.services.appointments import AppointmentService
from receptionist.services.availability import AvailabilityService
from receptionist.services.clinic import ClinicService
from receptionist.services.conversations import ConversationService
from receptionist.services.embeddings import create_embedder
from receptionist.services.handoff import HandoffService
from receptionist.services.knowledge import KnowledgeService


@dataclass(frozen=True)
class Container:
    settings: Settings
    pool: asyncpg.Pool
    clinic: ClinicService
    availability: AvailabilityService
    appointments: AppointmentService
    knowledge: KnowledgeService
    handoffs: HandoffService
    conversations: ConversationService
    brain: ReceptionistBrain


@asynccontextmanager
async def build_container(settings: Settings) -> AsyncIterator[Container]:
    async with create_pool(settings.database_url) as pool:
        clinic = ClinicService(pool)
        availability = AvailabilityService(pool, settings)
        appointments = AppointmentService(pool, availability)
        knowledge = KnowledgeService(pool, settings, create_embedder(settings))
        handoffs = HandoffService(pool)
        conversations = ConversationService(pool)
        toolbox = Toolbox(settings, clinic, availability, appointments, knowledge, handoffs)
        brain = ReceptionistBrain(
            settings, create_llm(settings), toolbox, clinic, conversations, handoffs
        )
        yield Container(
            settings,
            pool,
            clinic,
            availability,
            appointments,
            knowledge,
            handoffs,
            conversations,
            brain,
        )
