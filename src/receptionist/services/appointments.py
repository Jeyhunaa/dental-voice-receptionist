"""Create, find, move and cancel appointments.

Two layers prevent double booking: the slot is recomputed inside the transaction, and a
PostgreSQL exclusion constraint rejects overlaps if two callers pass that check together.
"""

import logging
import secrets
from datetime import datetime
from uuid import UUID

import asyncpg

from receptionist.language.text import fold, names_match, normalize_phone
from receptionist.models import Appointment, DomainError, SlotUnavailable
from receptionist.services.availability import AvailabilityService, Connection

log = logging.getLogger(__name__)

_SELECT = """
    SELECT a.id, a.code, a.doctor_id, d.full_name AS doctor, a.service_id, s.name AS service,
           p.full_name AS patient_name, p.phone, a.starts_at, a.ends_at, a.status
    FROM appointments a
    JOIN doctors d ON d.id = a.doctor_id
    JOIN services s ON s.id = a.service_id
    JOIN patients p ON p.id = a.patient_id
"""


def _overlap_error(exc: asyncpg.ExclusionViolationError) -> SlotUnavailable:
    if exc.constraint_name == "appointments_patient_no_overlap":
        return SlotUnavailable("Bu pasiyentin həmin vaxta başqa qəbulu var.")
    return SlotUnavailable()


def clean_name(raw: str) -> str:
    name = " ".join(raw.split())
    if len(name) > 80 or len(name.split()) < 2 or any(c.isdigit() for c in name):
        raise DomainError("invalid_name", "Zəhmət olmasa, ad və soyadı tam deyin.")
    return name


def clean_phone(raw: str) -> str:
    phone = normalize_phone(raw)
    if phone is None:
        raise DomainError("invalid_phone", "Telefon nömrəsi düzgün deyil. Nümunə: 050 123 45 67.")
    return phone


class AppointmentService:
    def __init__(self, pool: asyncpg.Pool, availability: AvailabilityService) -> None:
        self._pool = pool
        self._availability = availability

    async def book(
        self,
        *,
        service_id: str,
        doctor_id: str,
        starts_at: datetime,
        patient_name: str,
        phone: str,
        conversation_id: UUID | None = None,
        idempotency_key: UUID | None = None,
        actor: str = "assistant",
    ) -> Appointment:
        """Book a slot. Repeating a call with the same idempotency key returns the first booking."""
        name, phone = clean_name(patient_name), clean_phone(phone)
        by_key = _SELECT + "WHERE a.idempotency_key = $1"
        async with self._pool.acquire() as conn:
            if idempotency_key and (row := await conn.fetchrow(by_key, idempotency_key)):
                return Appointment(**dict(row))
            for _ in range(5):
                try:
                    async with conn.transaction():
                        slot = await self._availability.get_slot(
                            service_id, doctor_id, starts_at, conn=conn
                        )
                        if slot is None:
                            raise SlotUnavailable()
                        patient_id = await conn.fetchval(
                            """
                            INSERT INTO patients (full_name, name_key, phone) VALUES ($1, $2, $3)
                            ON CONFLICT (phone, name_key) DO UPDATE SET full_name = EXCLUDED.full_name
                            RETURNING id
                            """,
                            name,
                            fold(name),
                            phone,
                        )
                        appointment_id = await conn.fetchval(
                            """
                            INSERT INTO appointments (code, idempotency_key, doctor_id, service_id,
                                patient_id, conversation_id, starts_at, ends_at)
                            VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id
                            """,
                            f"{secrets.randbelow(900_000) + 100_000}",
                            idempotency_key,
                            doctor_id,
                            service_id,
                            patient_id,
                            conversation_id,
                            slot.starts_at,
                            slot.ends_at,
                        )
                        await self._record(
                            conn, appointment_id, "booked", actor, {"starts_at": slot.starts_at}
                        )
                        return await self._get(conn, appointment_id)
                except (asyncpg.ExclusionViolationError, SlotUnavailable) as exc:
                    # The same confirmation may have arrived twice at the same moment.
                    if idempotency_key and (row := await conn.fetchrow(by_key, idempotency_key)):
                        return Appointment(**dict(row))
                    if isinstance(exc, SlotUnavailable):
                        raise
                    raise _overlap_error(exc) from exc
                except asyncpg.UniqueViolationError as exc:
                    if idempotency_key and (row := await conn.fetchrow(by_key, idempotency_key)):
                        return Appointment(**dict(row))
                    if exc.constraint_name != "appointments_code_key":
                        raise
        raise DomainError("code_exhausted", "Texniki xəta baş verdi. Yenidən cəhd edin.")

    async def find_verified(
        self, phone: str, *, code: str | None = None, full_name: str | None = None
    ) -> list[Appointment]:
        """Return upcoming appointments when the phone AND either the code or the name match."""
        normalized = normalize_phone(phone)
        if normalized is None or not (code or full_name):
            return []
        rows = await self._pool.fetch(
            _SELECT
            + "WHERE p.phone = $1 AND a.status = 'booked' AND a.starts_at > now() ORDER BY a.starts_at",
            normalized,
        )
        found = [Appointment(**dict(r)) for r in rows]
        if code:
            digits = "".join(c for c in code if c.isdigit())
            return [a for a in found if a.code == digits]
        return [a for a in found if names_match(a.patient_name, full_name or "")]

    async def get_by_code(self, code: str) -> Appointment | None:
        row = await self._pool.fetchrow(_SELECT + "WHERE a.code = $1", code)
        return Appointment(**dict(row)) if row else None

    async def reschedule(
        self,
        code: str,
        new_start: datetime,
        *,
        doctor_id: str | None = None,
        actor: str = "assistant",
    ) -> Appointment:
        """Move an appointment. The old time is released only if the new one is secured."""
        async with self._pool.acquire() as conn:
            try:
                async with conn.transaction():
                    current = await self._lock_active(conn, code)
                    target = doctor_id or current.doctor_id
                    if current.starts_at == new_start and current.doctor_id == target:
                        return current
                    slot = await self._availability.get_slot(
                        current.service_id,
                        target,
                        new_start,
                        conn=conn,
                        ignore_appointment=current.id,
                    )
                    if slot is None:
                        raise SlotUnavailable()
                    await conn.execute(
                        "UPDATE appointments SET doctor_id = $2, starts_at = $3, ends_at = $4, "
                        "updated_at = now() WHERE id = $1",
                        current.id,
                        target,
                        slot.starts_at,
                        slot.ends_at,
                    )
                    await self._record(
                        conn,
                        current.id,
                        "rescheduled",
                        actor,
                        {"from": current.starts_at, "to": slot.starts_at},
                    )
                    return await self._get(conn, current.id)
            except asyncpg.ExclusionViolationError as exc:
                raise _overlap_error(exc) from exc

    async def cancel(self, code: str, *, actor: str = "assistant") -> Appointment:
        """Cancel an appointment. Cancelling twice is harmless."""
        async with self._pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(_SELECT + "WHERE a.code = $1 FOR UPDATE OF a", code)
            if row and row["status"] == "cancelled":
                return Appointment(**dict(row))
            current = await self._lock_active(conn, code)
            await conn.execute(
                "UPDATE appointments SET status = 'cancelled', updated_at = now() WHERE id = $1",
                current.id,
            )
            await self._record(
                conn, current.id, "cancelled", actor, {"starts_at": current.starts_at}
            )
            return await self._get(conn, current.id)

    async def list_upcoming(self, limit: int = 100) -> list[Appointment]:
        rows = await self._pool.fetch(
            _SELECT
            + "WHERE a.starts_at > now() - interval '12 hours' ORDER BY a.starts_at LIMIT $1",
            limit,
        )
        return [Appointment(**dict(r)) for r in rows]

    async def _lock_active(self, conn: Connection, code: str) -> Appointment:
        row = await conn.fetchrow(_SELECT + "WHERE a.code = $1 FOR UPDATE OF a", code)
        if row is None or row["status"] != "booked":
            raise DomainError("not_found", "Aktiv qəbul tapılmadı.")
        appointment = Appointment(**dict(row))
        if appointment.starts_at <= self._availability.now():
            raise DomainError("already_started", "Vaxtı keçmiş qəbulu dəyişmək mümkün deyil.")
        return appointment

    @staticmethod
    async def _get(conn: Connection, appointment_id: UUID) -> Appointment:
        row = await conn.fetchrow(_SELECT + "WHERE a.id = $1", appointment_id)
        assert row is not None
        return Appointment(**dict(row))

    @staticmethod
    async def _record(
        conn: Connection, appointment_id: UUID, event: str, actor: str, details: dict[str, object]
    ) -> None:
        await conn.execute(
            "INSERT INTO appointment_events (appointment_id, event, actor, details) VALUES ($1, $2, $3, $4)",
            appointment_id,
            event,
            actor,
            details,
        )
        log.log(
            logging.DEBUG if actor == "seed" else logging.INFO,
            "appointment changed",
            extra={"event": event, "appointment_id": str(appointment_id), "actor": actor},
        )
