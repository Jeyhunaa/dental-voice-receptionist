"""Conversation behaviour through the same entry point that text chat and voice use."""

import asyncio
from dataclasses import replace

import pytest
from conftest import ScriptedLLM, book, talk

from receptionist.agent.brain import TECHNICAL_REPLY, ReceptionistBrain
from receptionist.agent.llm import LLMError, TextDelta, ToolCall, ToolCalls
from receptionist.agent.tools import Toolbox
from receptionist.container import Container
from receptionist.language.text import MONTHS
from receptionist.models import Slot


def with_llm(c: Container, llm: ScriptedLLM) -> Container:
    toolbox = Toolbox(c.settings, c.clinic, c.availability, c.appointments, c.knowledge, c.handoffs)
    return replace(
        c, brain=ReceptionistBrain(c.settings, llm, toolbox, c.clinic, c.conversations, c.handoffs)
    )


def spoken_day(slot: Slot) -> str:
    return f"{slot.starts_at.day} {MONTHS[slot.starts_at.month - 1]}"


def prepare(slot: Slot, **changes: str) -> list:
    args = {
        "service_id": "cleaning", "doctor_id": slot.doctor_id, "day": slot.starts_at.date().isoformat(),
        "start_time": f"{slot.starts_at:%H:%M}", "patient_name": "Leyla Həsənova", "phone": "0501112233",
    }  # fmt: skip
    return [ToolCalls([ToolCall("prepare_booking", {**args, **changes})])]


async def booked(c: Container) -> int:
    return await c.pool.fetchval("SELECT count(*) FROM appointments WHERE status = 'booked'")


async def test_book_then_reschedule_then_cancel(container: Container, slot: Slot) -> None:
    c, conversation = container, await container.conversations.create("text")
    reply = await talk(
        c, conversation, f"Dr. Aysel Məmmədovaya diş təmizləməyə {spoken_day(slot)} yazılmaq istəyirəm",
        f"saat {slot.starts_at:%H:%M}", "Leyla Həsənova", "050 111 22 33",
    )  # fmt: skip
    assert "Təsdiqləyirsiniz?" in reply
    assert await booked(c) == 0  # nothing is saved before the yes

    reply = await talk(c, conversation, "Bəli")
    code = await c.pool.fetchval("SELECT code FROM appointments")
    assert code in reply and await booked(c) == 1

    day = slot.starts_at.date()
    target = [s for s in await c.availability.find_slots("cleaning", day, day, slot.doctor_id)][-1]
    other = await c.conversations.create("text")
    reply = await talk(
        c,
        other,
        "Qəbulumu dəyişmək istəyirəm",
        "0501112233",
        code,
        f"{spoken_day(target)} saat {target.starts_at:%H:%M}",
    )
    assert "əvəzinə" in reply
    assert "dəyişdirildi" in await talk(c, other, "hə, düzdür")
    moved = await c.appointments.get_by_code(code)
    assert moved and moved.starts_at == target.starts_at

    third = await c.conversations.create("text")
    reply = await talk(c, third, "Qəbulu ləğv etmək istəyirəm", "0501112233", "Leyla Həsənova")
    assert "ləğvi" in reply and await booked(c) == 1
    assert "ləğv edildi" in await talk(c, third, "bəli, ləğv edin")
    assert await booked(c) == 0


async def test_no_and_unclear_answers_do_not_save(container: Container, slot: Slot) -> None:
    c = with_llm(
        container, ScriptedLLM(prepare(slot), [TextDelta("Hansı saat uyğundur?")], prepare(slot))
    )
    conversation = await c.conversations.create("text")
    await talk(c, conversation, "yazılmaq istəyirəm")
    await talk(c, conversation, "bəli, amma başqa saata")
    assert await booked(c) == 0
    await talk(c, conversation, "yaxşı, həmin saat olsun da")
    assert "dəyişmədim" in await talk(c, conversation, "yox")
    assert await booked(c) == 0


async def test_yes_to_another_question_reads_the_change_back_again(
    container: Container, slot: Slot
) -> None:
    c = with_llm(
        container, ScriptedLLM(prepare(slot), [TextDelta("Bəli, var. Başqa sualınız var?")])
    )
    conversation = await c.conversations.create("text")
    await talk(c, conversation, "yazılmaq istəyirəm", "lift də var?")
    assert "Təsdiqləyirsiniz?" in await talk(c, conversation, "bəli")
    assert await booked(c) == 0
    assert "Qeyd olundunuz" in await talk(c, conversation, "bəli")


async def test_interrupted_readback_must_be_repeated(container: Container, slot: Slot) -> None:
    c = with_llm(container, ScriptedLLM(prepare(slot)))
    conversation = await c.conversations.create("voice")
    await talk(c, conversation, "yazılmaq istəyirəm")
    await c.brain.readback_interrupted(conversation)
    assert "Təsdiqləyirsiniz?" in await talk(c, conversation, "bəli")
    assert await booked(c) == 0


async def test_slot_taken_between_readback_and_yes(container: Container, slot: Slot) -> None:
    c = with_llm(container, ScriptedLLM(prepare(slot)))
    conversation = await c.conversations.create("text")
    await talk(c, conversation, "yazılmaq istəyirəm")
    await book(c, slot, "Orxan Vəliyev", "0502223344")
    reply = await talk(c, conversation, "bəli")
    assert "artıq boş deyil" in reply and "Ən yaxın boş vaxtlar" in reply
    assert await booked(c) == 1


async def test_two_people_confirm_the_same_slot_at_once(container: Container, slot: Slot) -> None:
    c = with_llm(
        container,
        ScriptedLLM(prepare(slot), prepare(slot, patient_name="Orxan Vəliyev", phone="0502223344")),
    )
    first, second = await c.conversations.create("text"), await c.conversations.create("text")
    await talk(c, first, "yazılmaq istəyirəm")
    await talk(c, second, "yazılmaq istəyirəm")
    replies = await asyncio.gather(talk(c, first, "bəli"), talk(c, second, "bəli"))
    assert sorted("Qeyd olundunuz" in r for r in replies) == [False, True]


async def test_emergency_skips_the_model_and_alerts_staff(container: Container) -> None:
    llm = ScriptedLLM()
    c = with_llm(container, llm)
    conversation = await c.conversations.create("text")
    assert "103" in await talk(c, conversation, "Kömək edin, nəfəs ala bilmirəm")
    assert not llm.requests
    [row] = await c.handoffs.list_all()
    assert row["kind"] == "emergency"


async def test_invented_price_is_corrected_with_a_tool(container: Container) -> None:
    llm = ScriptedLLM(
        [TextDelta("Rentgen 99 manatdır.")],
        [ToolCalls([ToolCall("get_service_price", {"service_id": "xray"})])],
        [TextDelta("Panoram rentgen 25 "), TextDelta("manatdır.")],
    )
    c = with_llm(container, llm)
    conversation = await c.conversations.create("text")
    assert await talk(c, conversation, "Rentgen neçəyədir?") == "Panoram rentgen 25 manatdır."
    assert "CORRECTION" in llm.requests[1].system


async def test_repeated_invention_is_replaced(container: Container) -> None:
    c = with_llm(container, ScriptedLLM([TextDelta("99 manatdır.")], [TextDelta("98 manatdır.")]))
    reply = await talk(c, await c.conversations.create("text"), "Rentgen neçəyədir?")
    assert "manat" not in reply


async def test_model_cannot_claim_or_commit_a_booking(container: Container) -> None:
    llm = ScriptedLLM(
        [ToolCalls([ToolCall("confirm_booking", {})])],
        [TextDelta("Qəbulunuz təsdiqləndi.")],
        [TextDelta("Qəbulunuz təsdiqləndi.")],
    )
    c = with_llm(container, llm)
    reply = await talk(c, await c.conversations.create("text"), "yazın məni")
    assert "Hələ heç bir dəyişiklik etməmişəm" in reply
    assert await booked(c) == 0


async def test_unverified_code_cannot_be_cancelled(container: Container, slot: Slot) -> None:
    made = await book(container, slot)
    llm = ScriptedLLM(
        [ToolCalls([ToolCall("prepare_cancellation", {"code": made.code})])],
        [TextDelta("Nömrənizi deyin.")],
    )
    c = with_llm(container, llm)
    conversation = await c.conversations.create("text")
    await talk(c, conversation, f"{made.code} qəbulunu ləğv et", "bəli")
    assert llm.requests[1].exchanges[0].results[0]["code"] == "not_verified"
    assert await booked(c) == 1


async def test_lookup_attempts_are_limited(container: Container) -> None:
    lookup = [
        ToolCalls([ToolCall("find_my_appointments", {"phone": "0501112233", "code": "111111"})])
    ]
    llm = ScriptedLLM(*[step for _ in range(4) for step in (lookup, [TextDelta("Tapılmadı.")])])
    c = with_llm(container, llm)
    conversation = await c.conversations.create("text")
    await talk(c, conversation, "a1", "a2", "a3", "a4")
    assert "Too many" in llm.requests[-1].exchanges[0].results[0]["error"]


async def test_model_failure_gives_a_polite_reply_and_a_staff_task(container: Container) -> None:
    c = with_llm(container, ScriptedLLM(LLMError("down")))
    assert await talk(c, await c.conversations.create("text"), "Salam") == TECHNICAL_REPLY
    [row] = await c.handoffs.list_all()
    assert row["kind"] == "technical"


async def test_unexpected_error_never_reaches_the_caller(container: Container) -> None:
    c = with_llm(container, ScriptedLLM(RuntimeError("bug")))
    assert await talk(c, await c.conversations.create("text"), "Salam") == TECHNICAL_REPLY


async def test_unknown_question_is_refused_and_logged(container: Container) -> None:
    reply = await talk(
        container, await container.conversations.create("text"), "Marsa bilet satırsınız?"
    )
    assert "məlumatım yoxdur" in reply
    assert await container.pool.fetchval("SELECT count(*) FROM unanswered_questions") == 1


async def test_handoff_collects_a_phone_number(container: Container) -> None:
    conversation = await container.conversations.create("text")
    reply = await talk(container, conversation, "Əməkdaşla danışmaq istəyirəm")
    assert "telefon nömrənizi" in reply
    [row] = await container.handoffs.list_all()
    assert row["phone"] is None


@pytest.mark.parametrize("stop_after", [1])
async def test_hanging_up_mid_reply_keeps_history(container: Container, stop_after: int) -> None:
    c = with_llm(container, ScriptedLLM([TextDelta("Birinci cümlə. İkinci cümlə. ")]))
    conversation = await c.conversations.create("voice")
    reply = c.brain.respond(conversation, "Salam")
    for _ in range(stop_after):
        await anext(reply)
    await reply.aclose()
    last = (await c.conversations.messages(conversation))[-1]
    assert last["content"] == "Birinci cümlə." and last["meta"]["interrupted"]
