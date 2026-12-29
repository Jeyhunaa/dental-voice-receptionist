"""Request and response bodies of the HTTP API."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from receptionist.models import Appointment, Doctor, Service


class ConversationCreated(BaseModel):
    id: UUID
    greeting: str


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class VoiceSession(BaseModel):
    conversation_id: UUID
    url: str
    token: str


class AppStatus(BaseModel):
    llm: str
    llm_is_ai: bool
    voice_available: bool
    voice_missing: list[str]
    faq_search: Literal["lexical", "hybrid"]


class ClinicOverview(BaseModel):
    info: list[dict[str, str]]
    services: list[Service]
    doctors: list[Doctor]


class StaffOverview(BaseModel):
    appointments: list[Appointment]
    handoffs: list[dict[str, Any]]
    unanswered: list[dict[str, Any]]
    conversations: list[dict[str, Any]]


class MessageOut(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    meta: dict[str, Any]
    created_at: datetime
