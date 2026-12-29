"""Read-only clinic facts: contact details, services, prices and doctors."""

import asyncpg

from receptionist.models import Doctor, Service


class ClinicService:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def info(self) -> list[dict[str, str]]:
        rows = await self._pool.fetch("SELECT key, label, value FROM clinic_info ORDER BY key")
        return [dict(r) for r in rows]

    async def services(self) -> list[Service]:
        rows = await self._pool.fetch("SELECT * FROM services ORDER BY name")
        return [Service(**dict(r)) for r in rows]

    async def doctors(self) -> list[Doctor]:
        rows = await self._pool.fetch(
            """
            SELECT d.id, d.full_name, d.specialty,
                   ARRAY(SELECT service_id FROM doctor_services s
                         WHERE s.doctor_id = d.id ORDER BY 1) AS service_ids,
                   ARRAY(SELECT DISTINCT weekday FROM working_hours w
                         WHERE w.doctor_id = d.id ORDER BY 1) AS working_days
            FROM doctors d WHERE d.is_active ORDER BY d.full_name
            """
        )
        return [Doctor(**dict(r)) for r in rows]
