"""Load the synthetic clinic, FAQ and appointment data."""

import json
import logging
import random
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import asyncpg

from receptionist.models import SlotUnavailable
from receptionist.services.appointments import AppointmentService
from receptionist.services.availability import AvailabilityService

log = logging.getLogger(__name__)


async def seed_clinic(pool: asyncpg.Pool, data_dir: Path) -> None:
    """Insert or update clinic facts and FAQs. Safe to run again; appointments are untouched."""
    clinic = json.loads((data_dir / "clinic.json").read_text(encoding="utf-8"))
    faqs = json.loads((data_dir / "faqs.json").read_text(encoding="utf-8"))
    async with pool.acquire() as conn, conn.transaction():
        await conn.executemany(
            "INSERT INTO clinic_info (key, label, value) VALUES ($1, $2, $3) "
            "ON CONFLICT (key) DO UPDATE SET label = EXCLUDED.label, value = EXCLUDED.value",
            [(i["key"], i["label"], i["value"]) for i in clinic["info"]],
        )
        await conn.executemany(
            """
            INSERT INTO services (id, name, description, aliases, duration_min, price_min, price_max)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, description = EXCLUDED.description,
                aliases = EXCLUDED.aliases, duration_min = EXCLUDED.duration_min,
                price_min = EXCLUDED.price_min, price_max = EXCLUDED.price_max
            """,
            [
                (
                    s["id"],
                    s["name"],
                    s["description"],
                    s["aliases"],
                    s["duration_min"],
                    s["price_min"],
                    s["price_max"],
                )
                for s in clinic["services"]
            ],
        )
        for d in clinic["doctors"]:
            await conn.execute(
                "INSERT INTO doctors (id, full_name, specialty) VALUES ($1, $2, $3) "
                "ON CONFLICT (id) DO UPDATE SET full_name = EXCLUDED.full_name, specialty = EXCLUDED.specialty",
                d["id"],
                d["full_name"],
                d["specialty"],
            )
            await conn.execute("DELETE FROM doctor_services WHERE doctor_id = $1", d["id"])
            await conn.executemany(
                "INSERT INTO doctor_services VALUES ($1, $2)", [(d["id"], s) for s in d["services"]]
            )
            await conn.execute("DELETE FROM working_hours WHERE doctor_id = $1", d["id"])
            await conn.executemany(
                "INSERT INTO working_hours VALUES ($1, $2, $3, $4)",
                [
                    (d["id"], int(day), *(time.fromisoformat(t) for t in block.split("-")))
                    for day, blocks in d["hours"].items()
                    for block in blocks
                ],
            )
        await conn.execute("DELETE FROM faqs")
        for f in faqs:
            await conn.execute(
                "INSERT INTO faqs (id, category, question, answer, reviewed_on) VALUES ($1, $2, $3, $4, $5)",
                f["id"],
                f["category"],
                f["question"],
                f["answer"],
                date.fromisoformat(f["reviewed_on"]),
            )
            await conn.executemany(
                "INSERT INTO faq_phrasings (faq_id, text) VALUES ($1, $2)",
                [(f["id"], text) for text in [f["question"], *f["alternatives"]]],
            )
    log.info("clinic data loaded", extra={"faqs": len(faqs), "services": len(clinic["services"])})


async def seed_appointments(
    pool: asyncpg.Pool, data_dir: Path, availability: AvailabilityService, appointments: AppointmentService,
    count: int = 60,
) -> int:  # fmt: skip
    """Fill the next two weeks with invented bookings, only when the table is empty."""
    if await pool.fetchval("SELECT EXISTS (SELECT 1 FROM appointments)"):
        return 0
    clinic = json.loads((data_dir / "clinic.json").read_text(encoding="utf-8"))
    rng = random.Random(7)
    today = datetime.now(UTC).date()
    created = 0
    for i in range(count):
        doctor = rng.choice(clinic["doctors"])
        service = rng.choice(doctor["services"])
        slots = await availability.find_slots(
            service, today, today + timedelta(days=14), doctor["id"]
        )
        if not slots:
            continue
        try:
            await appointments.book(
                service_id=service,
                doctor_id=doctor["id"],
                starts_at=rng.choice(slots).starts_at,
                patient_name=rng.choice(clinic["sample_patients"]),
                phone=f"+99450000{i:04d}",
                actor="seed",
            )
            created += 1
        except SlotUnavailable:
            continue
    return created
