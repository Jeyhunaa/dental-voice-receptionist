"""Domain models shared by the services, the agent and the API."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class DomainError(Exception):
    """An expected business failure with a stable code and an Azerbaijani explanation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class SlotUnavailable(DomainError):
    def __init__(self, message: str = "Bu vaxt artıq boş deyil.") -> None:
        super().__init__("slot_unavailable", message)


class Service(BaseModel):
    id: str
    name: str
    description: str
    aliases: list[str]
    duration_min: int
    price_min: int
    price_max: int

    @property
    def price_text(self) -> str:
        if self.price_min == self.price_max:
            return f"{self.price_min} manat"
        return f"{self.price_min}–{self.price_max} manat"


class Doctor(BaseModel):
    id: str
    full_name: str
    specialty: str
    service_ids: list[str]
    working_days: list[int]


class Slot(BaseModel):
    doctor_id: str
    doctor: str
    starts_at: datetime
    ends_at: datetime


class Appointment(BaseModel):
    id: UUID
    code: str
    doctor_id: str
    doctor: str
    service_id: str
    service: str
    patient_name: str
    phone: str
    starts_at: datetime
    ends_at: datetime
    status: Literal["booked", "cancelled"]


class FaqHit(BaseModel):
    faq_id: str
    question: str
    answer: str
    lexical: float = 0.0
    cosine: float = 0.0


class PendingAction(BaseModel):
    """A change that has been read back to the caller and still needs a clear yes."""

    id: UUID = Field(default_factory=uuid4)
    kind: Literal["book", "reschedule", "cancel"]
    summary: str
    service_id: str | None = None
    doctor_id: str | None = None
    starts_at: datetime | None = None
    patient_name: str | None = None
    phone: str | None = None
    code: str | None = None
    created_at: datetime
    armed: bool = True  # only the turn right after the read-back may confirm it


class ConversationState(BaseModel):
    pending: PendingAction | None = None
    verified_codes: list[str] = Field(default_factory=list)
    failed_lookups: int = 0
    patient_name: str | None = None
    phone: str | None = None
    tool_results: list[dict[str, Any]] = Field(default_factory=list)
