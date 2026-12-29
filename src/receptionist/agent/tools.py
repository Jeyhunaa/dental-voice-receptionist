"""Tools the language model may call.

Read tools return database facts. "prepare_*" tools only validate a change and store it as a
pending action; nothing is written to the calendar until the caller confirms, and the model has
no tool for that step.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from receptionist.config import Settings
from receptionist.language.text import WEEKDAYS, long_date, pretty_phone
from receptionist.models import (
    Appointment,
    ConversationState,
    DomainError,
    PendingAction,
    Slot,
    SlotUnavailable,
)
from receptionist.services.appointments import AppointmentService, clean_name, clean_phone
from receptionist.services.availability import AvailabilityService
from receptionist.services.clinic import ClinicService
from receptionist.services.handoff import HandoffService
from receptionist.services.knowledge import KnowledgeService

log = logging.getLogger(__name__)
MAX_SLOTS = 6


# --- Arguments ----------------------------------------------------------------


class NoArgs(BaseModel):
    pass


class PriceArgs(BaseModel):
    service_id: str = Field(description="Service id from the catalogue")


class SlotArgs(BaseModel):
    service_id: str = Field(description="Service id from the catalogue")
    date_from: date = Field(description="First day to search, YYYY-MM-DD")
    date_to: date | None = Field(
        default=None, description="Last day to search; defaults to date_from"
    )
    doctor_id: str | None = Field(
        default=None, description="Only if the caller asked for a specific doctor"
    )
    preferred_time: time | None = Field(
        default=None, description="HH:MM if the caller named a time"
    )
    part_of_day: Literal["morning", "afternoon", "evening"] | None = None


class BookArgs(BaseModel):
    service_id: str
    doctor_id: str
    day: date = Field(description="YYYY-MM-DD")
    start_time: time = Field(description="HH:MM")
    patient_name: str = Field(description="First and last name exactly as the caller said")
    phone: str = Field(description="Phone number exactly as the caller said")


class LookupArgs(BaseModel):
    phone: str
    code: str | None = Field(default=None, description="6-digit appointment code, if known")
    full_name: str | None = Field(
        default=None, description="First and last name, if the code is unknown"
    )


class RescheduleArgs(BaseModel):
    code: str = Field(description="Code of an appointment found with find_my_appointments")
    new_day: date
    new_start_time: time
    doctor_id: str | None = Field(default=None, description="Only when changing the doctor")


class CancelArgs(BaseModel):
    code: str = Field(description="Code of an appointment found with find_my_appointments")


class FaqArgs(BaseModel):
    question: str = Field(description="The caller's question in Azerbaijani, self-contained")


class HandoffArgs(BaseModel):
    reason: str = Field(description="Short summary for staff, in Azerbaijani")
    patient_name: str | None = None
    phone: str | None = None


# --- Results ------------------------------------------------------------------


@dataclass
class ToolContext:
    conversation_id: UUID
    state: ConversationState


@dataclass(frozen=True)
class ToolOutcome:
    """`reply` is exact text for the caller. When set, the model does not phrase the result."""

    result: dict[str, Any]
    reply: str | None = None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args: type[BaseModel]
    handler: Callable[[Any, ToolContext], Awaitable[ToolOutcome]] = field(repr=False)


class Toolbox:
    def __init__(
        self,
        settings: Settings,
        clinic: ClinicService,
        availability: AvailabilityService,
        appointments: AppointmentService,
        knowledge: KnowledgeService,
        handoffs: HandoffService,
    ) -> None:
        self._settings = settings
        self._clinic = clinic
        self._availability = availability
        self._appointments = appointments
        self._knowledge = knowledge
        self._handoffs = handoffs
        self.specs = [
            ToolSpec(
                "get_clinic_info",
                "Address, phone and working hours of the clinic.",
                NoArgs,
                self._info,
            ),
            ToolSpec(
                "get_service_price", "Price and duration of one service.", PriceArgs, self._price
            ),
            ToolSpec(
                "find_slots",
                "Free appointment times. The only source of availability.",
                SlotArgs,
                self._slots,
            ),
            ToolSpec(
                "prepare_booking",
                "Validate a new appointment and read it back. Call once service, doctor, day, time, full name and phone are known.",
                BookArgs,
                self._prepare_booking,
            ),
            ToolSpec(
                "find_my_appointments",
                "Find the caller's appointments. Needs the phone plus either the code or the full name.",
                LookupArgs,
                self._lookup,
            ),
            ToolSpec(
                "prepare_reschedule",
                "Validate a new time for a found appointment and read it back.",
                RescheduleArgs,
                self._prepare_reschedule,
            ),
            ToolSpec(
                "prepare_cancellation",
                "Read back a cancellation of a found appointment.",
                CancelArgs,
                self._prepare_cancel,
            ),
            ToolSpec(
                "search_faq",
                "Clinic policies and practical questions: payment, insurance, parking, documents, children, etc.",
                FaqArgs,
                self._faq,
            ),
            ToolSpec(
                "handoff_to_human",
                "Ask staff to call the caller back. Use for complaints, complex cases or when the caller wants a person.",
                HandoffArgs,
                self._handoff,
            ),
        ]
        self._by_name = {s.name: s for s in self.specs}

    async def run(self, name: str, args: dict[str, Any], ctx: ToolContext) -> ToolOutcome:
        """Validate and execute one tool call. Expected failures become results the model can use."""
        spec = self._by_name.get(name)
        if spec is None:
            return ToolOutcome({"error": f"unknown tool {name}"})
        try:
            return await spec.handler(spec.args.model_validate(args), ctx)
        except ValidationError as exc:
            problems = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
            return ToolOutcome({"error": "invalid arguments", "details": problems})
        except DomainError as exc:
            return ToolOutcome({"error": exc.message, "code": exc.code})

    # --- Facts ---

    async def _info(self, _: NoArgs, __: ToolContext) -> ToolOutcome:
        return ToolOutcome({i["label"]: i["value"] for i in await self._clinic.info()})

    async def _price(self, args: PriceArgs, _: ToolContext) -> ToolOutcome:
        service = next((s for s in await self._clinic.services() if s.id == args.service_id), None)
        if service is None:
            raise DomainError("unknown_service", "Belə xidmət tapılmadı.")
        return ToolOutcome(
            {
                "service": service.name,
                "price": service.price_text,
                "duration_minutes": service.duration_min,
                "note": service.description,
            }
        )

    async def _slots(self, args: SlotArgs, _: ToolContext) -> ToolOutcome:
        last_day = args.date_to or args.date_from
        slots = await self._availability.find_slots(
            args.service_id, args.date_from, last_day, args.doctor_id
        )
        matching = [s for s in slots if _in_part_of_day(s, args.part_of_day)]
        result: dict[str, Any] = {}
        if args.preferred_time:
            target = args.preferred_time
            exact = [s for s in matching if s.starts_at.time() == target]
            result["requested_time_available"] = bool(exact)
            matching = exact or sorted(
                matching, key=lambda s: (s.starts_at.date(), _distance(s, target))
            )
        chosen = _spread(matching, nearest_first=args.preferred_time is not None)
        result["slots"] = [slot_dict(s) for s in chosen]
        if not chosen:
            later = await self._availability.find_slots(
                args.service_id, args.date_from, args.date_from + timedelta(days=30), args.doctor_id
            )
            result["next_available"] = [slot_dict(s) for s in _spread(later)[:3]]
        return ToolOutcome(result)

    async def _faq(self, args: FaqArgs, ctx: ToolContext) -> ToolOutcome:
        hits = await self._knowledge.answer(args.question)
        if not hits:
            await self._knowledge.log_unanswered(args.question, ctx.conversation_id)
            return ToolOutcome(
                {
                    "found": False,
                    "instruction": "Say you do not have this information and offer staff.",
                }
            )
        return ToolOutcome(
            {
                "found": True,
                "answers": [{"question": h.question, "answer": h.answer} for h in hits[:2]],
            }
        )

    # --- Prepared changes ---

    async def _prepare_booking(self, args: BookArgs, ctx: ToolContext) -> ToolOutcome:
        name, phone = clean_name(args.patient_name), clean_phone(args.phone)
        starts_at = self._local(args.day, args.start_time)
        slot = await self._availability.get_slot(args.service_id, args.doctor_id, starts_at)
        if slot is None:
            return await self._alternatives(args.service_id, args.day, args.doctor_id)
        service = next(s for s in await self._clinic.services() if s.id == args.service_id)
        ctx.state.patient_name, ctx.state.phone = name, phone
        return self._pend(
            ctx,
            PendingAction(
                kind="book",
                summary=f"{service.name}, {slot.doctor}, {self.when(starts_at)}, pasiyent {name}, telefon {pretty_phone(phone)}",
                service_id=args.service_id,
                doctor_id=args.doctor_id,
                starts_at=starts_at,
                patient_name=name,
                phone=phone,
                created_at=self._availability.now(),
            ),
        )

    async def _lookup(self, args: LookupArgs, ctx: ToolContext) -> ToolOutcome:
        if ctx.state.failed_lookups >= self._settings.max_failed_lookups:
            return ToolOutcome({"error": "Too many failed attempts. Offer handoff_to_human."})
        if not (args.code or args.full_name):
            return ToolOutcome({"error": "Ask for the appointment code or the full name."})
        found = await self._appointments.find_verified(
            args.phone, code=args.code, full_name=args.full_name
        )
        if not found:
            ctx.state.failed_lookups += 1
            return ToolOutcome(
                {
                    "found": False,
                    "instruction": "Say no matching appointment was found; do not say which detail was wrong.",
                }
            )
        ctx.state.verified_codes = [a.code for a in found]
        ctx.state.phone, ctx.state.patient_name = found[0].phone, found[0].patient_name
        return ToolOutcome(
            {"found": True, "appointments": [self._appointment_dict(a) for a in found]}
        )

    async def _prepare_reschedule(self, args: RescheduleArgs, ctx: ToolContext) -> ToolOutcome:
        current = await self._verified(args.code, ctx)
        doctor_id = args.doctor_id or current.doctor_id
        starts_at = self._local(args.new_day, args.new_start_time)
        slot = await self._availability.get_slot(
            current.service_id, doctor_id, starts_at, ignore_appointment=current.id
        )
        if slot is None:
            return await self._alternatives(current.service_id, args.new_day, doctor_id)
        return self._pend(
            ctx,
            PendingAction(
                kind="reschedule",
                summary=f"{current.service} qəbulu {self.when(current.starts_at)} əvəzinə {slot.doctor}, {self.when(starts_at)}",
                doctor_id=doctor_id,
                service_id=current.service_id,
                starts_at=starts_at,
                code=current.code,
                created_at=self._availability.now(),
            ),
        )

    async def _prepare_cancel(self, args: CancelArgs, ctx: ToolContext) -> ToolOutcome:
        current = await self._verified(args.code, ctx)
        return self._pend(
            ctx,
            PendingAction(
                kind="cancel",
                summary=f"{current.service}, {current.doctor}, {self.when(current.starts_at)} qəbulunun ləğvi",
                code=current.code,
                created_at=self._availability.now(),
            ),
        )

    async def commit(self, action: PendingAction, ctx: ToolContext) -> str:
        """Apply a confirmed action and return the exact confirmation text. Called by the brain only."""
        try:
            if action.kind == "book":
                assert action.service_id and action.doctor_id and action.starts_at
                assert action.patient_name and action.phone
                made = await self._appointments.book(
                    service_id=action.service_id,
                    doctor_id=action.doctor_id,
                    starts_at=action.starts_at,
                    patient_name=action.patient_name,
                    phone=action.phone,
                    conversation_id=ctx.conversation_id,
                    idempotency_key=action.id,
                )
                ctx.state.verified_codes = [*ctx.state.verified_codes, made.code]
                return (
                    f"Qeyd olundunuz: {made.doctor}, {self.when(made.starts_at)}. Qəbul kodunuz {made.code}. "
                    "Başqa nə ilə kömək edə bilərəm?"
                )
            assert action.code
            if action.kind == "reschedule":
                assert action.starts_at
                moved = await self._appointments.reschedule(
                    action.code, action.starts_at, doctor_id=action.doctor_id
                )
                return (
                    f"Qəbulunuz dəyişdirildi: {moved.doctor}, {self.when(moved.starts_at)}. Kodunuz eynidir: {moved.code}. "
                    "Başqa nə ilə kömək edə bilərəm?"
                )
            await self._appointments.cancel(action.code)
            return "Qəbulunuz ləğv edildi. Başqa nə ilə kömək edə bilərəm?"
        except SlotUnavailable as exc:
            text = exc.message
            if action.service_id and action.starts_at:
                day = action.starts_at.date()
                slots = await self._availability.find_slots(
                    action.service_id, day, day + timedelta(days=14), action.doctor_id
                )
                if options := _spread(slots)[:3]:
                    ctx.state.tool_results.append(
                        {"tool": "find_slots", "result": {"slots": [slot_dict(s) for s in options]}}
                    )
                    text += (
                        " Ən yaxın boş vaxtlar: "
                        + "; ".join(self.when(s.starts_at) for s in options)
                        + ". Hansı uyğundur?"
                    )
            return text
        except DomainError as exc:
            return exc.message

    @staticmethod
    def confirmation_text(action: PendingAction) -> str:
        return f"Yoxlayaq: {action.summary}. Təsdiqləyirsiniz?"

    async def _handoff(self, args: HandoffArgs, ctx: ToolContext) -> ToolOutcome:
        phone = clean_phone(args.phone) if args.phone else ctx.state.phone
        name = args.patient_name or ctx.state.patient_name
        ctx.state.phone, ctx.state.patient_name = phone, name
        await self._handoffs.create(
            "request",
            args.reason,
            conversation_id=ctx.conversation_id,
            patient_name=name,
            phone=phone,
        )
        if phone:
            reply = f"Müraciətinizi əməkdaşımıza ötürdüm. Sizə {pretty_phone(phone)} nömrəsi ilə zəng edəcəklər."
        else:
            reply = "Müraciətinizi qeyd etdim. Əməkdaşımız sizə zəng etsin deyə, ad və telefon nömrənizi deyin."
        return ToolOutcome({"recorded": True, "has_phone": bool(phone)}, reply=reply)

    # --- Helpers ---

    def when(self, moment: datetime) -> str:
        local = moment.astimezone(self._settings.tz)
        return f"{long_date(local.date())}, saat {local:%H:%M}"

    def _local(self, day: date, at: time) -> datetime:
        return datetime.combine(
            day, at.replace(second=0, microsecond=0, tzinfo=None), self._settings.tz
        )

    def _pend(self, ctx: ToolContext, action: PendingAction) -> ToolOutcome:
        ctx.state.pending = action
        return ToolOutcome(
            {"awaiting_confirmation": action.summary}, reply=self.confirmation_text(action)
        )

    async def _verified(self, code: str, ctx: ToolContext) -> Appointment:
        digits = "".join(c for c in code if c.isdigit())
        if digits not in ctx.state.verified_codes:
            raise DomainError("not_verified", "First verify the caller with find_my_appointments.")
        appointment = await self._appointments.get_by_code(digits)
        if appointment is None or appointment.status != "booked":
            raise DomainError("not_found", "Aktiv qəbul tapılmadı.")
        return appointment

    async def _alternatives(self, service_id: str, day: date, doctor_id: str | None) -> ToolOutcome:
        slots = await self._availability.find_slots(
            service_id, day, day + timedelta(days=14), doctor_id
        )
        return ToolOutcome(
            {
                "error": "Bu vaxt boş deyil.",
                "code": "slot_unavailable",
                "slots": [slot_dict(s) for s in _spread(slots)],
            }
        )

    def _appointment_dict(self, a: Appointment) -> dict[str, Any]:
        local = a.starts_at.astimezone(self._settings.tz)
        return {
            "code": a.code,
            "service": a.service,
            "service_id": a.service_id,
            "doctor": a.doctor,
            "doctor_id": a.doctor_id,
            "day": local.date().isoformat(),
            "when": self.when(a.starts_at),
        }


def slot_dict(slot: Slot) -> dict[str, str]:
    day = slot.starts_at.date()
    return {
        "doctor": slot.doctor,
        "doctor_id": slot.doctor_id,
        "day": day.isoformat(),
        "day_name": long_date(day),
        "weekday": WEEKDAYS[day.weekday()],
        "time": f"{slot.starts_at:%H:%M}",
    }


def _in_part_of_day(slot: Slot, part: str | None) -> bool:
    hour = slot.starts_at.hour
    return {None: True, "morning": hour < 12, "afternoon": 12 <= hour < 17, "evening": hour >= 17}[
        part
    ]


def _distance(slot: Slot, target: time) -> int:
    start = slot.starts_at
    return abs((start.hour * 60 + start.minute) - (target.hour * 60 + target.minute))


def _spread(slots: list[Slot], per_day: int = 3, *, nearest_first: bool = False) -> list[Slot]:
    """Offer a few options per doctor and day, spaced across the day rather than back to back."""
    groups: dict[tuple[str, date], list[Slot]] = {}
    for slot in slots:
        groups.setdefault((slot.doctor_id, slot.starts_at.date()), []).append(slot)
    chosen: list[Slot] = []
    for group in groups.values():
        if nearest_first or len(group) <= per_day:
            chosen += group[:per_day]
        else:
            chosen += [group[round(i * (len(group) - 1) / (per_day - 1))] for i in range(per_day)]
    return chosen[:MAX_SLOTS]
