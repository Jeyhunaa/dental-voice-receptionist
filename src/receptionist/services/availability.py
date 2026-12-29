"""Free-slot calculation: working hours minus bookings minus time off."""

from datetime import UTC, date, datetime, timedelta
from typing import TypeAlias
from uuid import UUID

import asyncpg

from receptionist.config import Settings
from receptionist.models import DomainError, Slot

Connection: TypeAlias = asyncpg.Connection | asyncpg.pool.PoolConnectionProxy


class AvailabilityService:
    def __init__(self, pool: asyncpg.Pool, settings: Settings) -> None:
        self._pool = pool
        self._settings = settings

    def now(self) -> datetime:
        return datetime.now(self._settings.tz)

    async def find_slots(
        self,
        service_id: str,
        first_day: date,
        last_day: date,
        doctor_id: str | None = None,
        *,
        conn: Connection | None = None,
        ignore_appointment: UUID | None = None,
    ) -> list[Slot]:
        """Return every bookable slot in the range, ordered by time."""
        db = conn or self._pool
        today = self.now().date()
        first_day = max(first_day, today)
        last_day = min(last_day, today + timedelta(days=self._settings.booking_horizon_days))
        if last_day < first_day:
            return []

        duration = await db.fetchval("SELECT duration_min FROM services WHERE id = $1", service_id)
        if duration is None:
            raise DomainError("unknown_service", "Belə xidmət tapılmadı.")

        hours = await db.fetch(
            """
            SELECT d.id, d.full_name, w.weekday, w.start_time, w.end_time
            FROM doctors d
            JOIN doctor_services ds ON ds.doctor_id = d.id AND ds.service_id = $1
            JOIN working_hours w ON w.doctor_id = d.id
            WHERE d.is_active AND ($2::text IS NULL OR d.id = $2)
            """,
            service_id,
            doctor_id,
        )
        if not hours:
            return []

        tz = self._settings.tz
        range_start = datetime.combine(first_day, datetime.min.time(), tz)
        range_end = datetime.combine(last_day + timedelta(days=1), datetime.min.time(), tz)
        busy = await db.fetch(
            """
            SELECT doctor_id, starts_at, ends_at FROM appointments
            WHERE status = 'booked' AND starts_at < $2 AND ends_at > $1
              AND ($3::uuid IS NULL OR id <> $3)
            UNION ALL
            SELECT doctor_id, starts_at, ends_at FROM time_off
            WHERE starts_at < $2 AND ends_at > $1
            """,
            range_start,
            range_end,
            ignore_appointment,
        )
        busy_by_doctor: dict[str, list[tuple[datetime, datetime]]] = {}
        for row in busy:
            busy_by_doctor.setdefault(row["doctor_id"], []).append(
                (row["starts_at"], row["ends_at"])
            )

        earliest = datetime.now(UTC) + timedelta(minutes=self._settings.min_lead_minutes)
        step = timedelta(minutes=self._settings.slot_step_minutes)
        length = timedelta(minutes=duration)
        slots: list[Slot] = []
        day = first_day
        while day <= last_day:
            for row in hours:
                if row["weekday"] != day.isoweekday():
                    continue
                start = datetime.combine(day, row["start_time"], tz)
                close = datetime.combine(day, row["end_time"], tz)
                while start + length <= close:
                    end = start + length
                    taken = busy_by_doctor.get(row["id"], [])
                    if start >= earliest and not any(s < end and e > start for s, e in taken):
                        slots.append(
                            Slot(
                                doctor_id=row["id"],
                                doctor=row["full_name"],
                                starts_at=start,
                                ends_at=end,
                            )
                        )
                    start += step
            day += timedelta(days=1)
        return sorted(slots, key=lambda s: (s.starts_at, s.doctor))

    async def get_slot(
        self,
        service_id: str,
        doctor_id: str,
        starts_at: datetime,
        *,
        conn: Connection | None = None,
        ignore_appointment: UUID | None = None,
    ) -> Slot | None:
        """Return the slot only if it can really be booked at this moment."""
        day = starts_at.astimezone(self._settings.tz).date()
        slots = await self.find_slots(
            service_id, day, day, doctor_id, conn=conn, ignore_appointment=ignore_appointment
        )
        return next((s for s in slots if s.starts_at == starts_at), None)
