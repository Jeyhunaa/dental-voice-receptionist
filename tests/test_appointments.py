"""Booking rules, including simultaneous callers."""

import asyncio
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from conftest import book

from receptionist.container import Container
from receptionist.models import Appointment, DomainError, Slot, SlotUnavailable


async def test_slots_respect_hours_duration_and_services(container: Container) -> None:
    first = container.availability.now().date() + timedelta(days=1)
    slots = await container.availability.find_slots("root-canal", first, first + timedelta(days=6))
    assert slots
    for s in slots:
        assert s.doctor_id == "aysel-mammadova"  # the only doctor offering it
        assert s.ends_at - s.starts_at == timedelta(minutes=90)
        assert s.starts_at.isoweekday() <= 5
        lunch = s.starts_at.replace(hour=13, minute=0), s.starts_at.replace(hour=14, minute=0)
        assert s.ends_at <= lunch[0] or s.starts_at >= lunch[1]


async def test_booked_slot_disappears_and_cancelling_returns_it(
    container: Container, slot: Slot
) -> None:
    made = await book(container, slot)
    assert await container.availability.get_slot("cleaning", slot.doctor_id, slot.starts_at) is None
    await container.appointments.cancel(made.code)
    assert await container.availability.get_slot("cleaning", slot.doctor_id, slot.starts_at) == slot


async def test_only_one_of_many_simultaneous_callers_gets_the_slot(
    container: Container, slot: Slot
) -> None:
    results = await asyncio.gather(
        *(book(container, slot, phone=f"05011122{i:02d}") for i in range(20)),
        return_exceptions=True,
    )
    assert sum(isinstance(r, Appointment) for r in results) == 1
    assert sum(isinstance(r, SlotUnavailable) for r in results) == 19


async def test_database_rejects_overlap_even_without_the_application_check(
    container: Container, slot: Slot
) -> None:
    import asyncpg

    made = await book(container, slot)
    with pytest.raises(asyncpg.ExclusionViolationError):
        await container.pool.execute(
            "INSERT INTO appointments (code, doctor_id, service_id, patient_id, starts_at, ends_at) "
            "SELECT '000001', doctor_id, service_id, patient_id, starts_at + interval '30 min', "
            "ends_at + interval '30 min' FROM appointments WHERE id = $1",
            made.id,
        )


async def test_repeated_confirmation_creates_one_booking(container: Container, slot: Slot) -> None:
    key = uuid4()

    async def once() -> Appointment:
        return await container.appointments.book(
            service_id="cleaning", doctor_id=slot.doctor_id, starts_at=slot.starts_at,
            patient_name="Leyla Həsənova", phone="0501112233", idempotency_key=key,
        )  # fmt: skip

    results = await asyncio.gather(*(once() for _ in range(5)))
    assert len({r.id for r in results}) == 1


async def test_patient_cannot_be_in_two_places(container: Container) -> None:
    first = container.availability.now().date() + timedelta(days=2)
    by_time: dict[datetime, list[Slot]] = {}
    for s in await container.availability.find_slots(
        "consultation", first, first + timedelta(days=10)
    ):
        by_time.setdefault(s.starts_at, []).append(s)
    pair = next(v for v in by_time.values() if len(v) > 1)

    async def make(s: Slot) -> Appointment:
        return await container.appointments.book(
            service_id="consultation", doctor_id=s.doctor_id, starts_at=s.starts_at,
            patient_name="Leyla Həsənova", phone="0501112233",
        )  # fmt: skip

    await make(pair[0])
    with pytest.raises(SlotUnavailable, match="başqa qəbulu"):
        await make(pair[1])


async def test_reschedule_moves_and_failed_move_keeps_the_old_time(
    container: Container, slot: Slot
) -> None:
    made = await book(container, slot)
    day = slot.starts_at.date()
    others = await container.availability.find_slots(
        "cleaning", day, day + timedelta(days=10), slot.doctor_id
    )
    blocked, free = others[-1], others[-4]
    await book(container, blocked, "Orxan Vəliyev", "0502223344")

    with pytest.raises(SlotUnavailable):
        await container.appointments.reschedule(made.code, blocked.starts_at)
    unchanged = await container.appointments.get_by_code(made.code)
    assert unchanged and unchanged.starts_at == slot.starts_at

    moved = await container.appointments.reschedule(made.code, free.starts_at)
    assert (moved.code, moved.starts_at) == (made.code, free.starts_at)
    assert await container.availability.get_slot("cleaning", slot.doctor_id, slot.starts_at)


async def test_invalid_times_are_refused(container: Container, slot: Slot) -> None:
    for bad in (
        slot.starts_at - timedelta(days=30),
        slot.starts_at.replace(hour=3),
        slot.starts_at + timedelta(minutes=7),
        slot.starts_at + timedelta(days=365),
    ):
        with pytest.raises(SlotUnavailable):
            await container.appointments.book(
                service_id="cleaning", doctor_id=slot.doctor_id, starts_at=bad,
                patient_name="Leyla Həsənova", phone="0501112233",
            )  # fmt: skip


async def test_time_off_blocks_slots(container: Container, slot: Slot) -> None:
    await container.pool.execute(
        "INSERT INTO time_off (doctor_id, starts_at, ends_at) VALUES ($1, $2, $3)",
        slot.doctor_id, slot.starts_at - timedelta(hours=1), slot.ends_at,
    )  # fmt: skip
    assert await container.availability.get_slot("cleaning", slot.doctor_id, slot.starts_at) is None


async def test_lookup_needs_two_matching_details(container: Container, slot: Slot) -> None:
    made = await book(container, slot)
    find = container.appointments.find_verified
    assert await find("0501112233") == []
    assert await find("0501112233", full_name="Orxan Vəliyev") == []
    assert await find("0509999999", code=made.code) == []
    assert [a.code for a in await find("050 111 22 33", code=made.code)] == [made.code]
    assert [a.code for a in await find("0501112233", full_name="leyla hesenova")] == [made.code]


async def test_bad_patient_details(container: Container, slot: Slot) -> None:
    with pytest.raises(DomainError, match="ad və soyad"):
        await book(container, slot, name="Leyla")
    with pytest.raises(DomainError, match="Telefon"):
        await book(container, slot, phone="123")


async def test_cancel_is_repeatable_and_every_change_is_recorded(
    container: Container, slot: Slot
) -> None:
    made = await book(container, slot)
    await container.appointments.cancel(made.code)
    await container.appointments.cancel(made.code)
    events = await container.pool.fetch(
        "SELECT event FROM appointment_events WHERE appointment_id = $1 ORDER BY id", made.id
    )
    assert [e["event"] for e in events] == ["booked", "cancelled"]
    with pytest.raises(DomainError):
        await container.appointments.reschedule(made.code, slot.starts_at + timedelta(days=1))
