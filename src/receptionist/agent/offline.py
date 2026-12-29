"""Scripted stand-in for the language model, used when no API key is configured.

This is keyword matching, not AI. It exists so the full booking flow can be demonstrated and
tested without accounts or cost. It uses the same tools, confirmation step and guard as Gemini.
"""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, time, timedelta
from typing import Any

from receptionist.agent.llm import ChatTurn, LLMEvent, LLMRequest, TextDelta, ToolCall, ToolCalls
from receptionist.language.text import MONTHS, WEEKDAYS, fold, normalize_phone
from receptionist.models import Doctor, Service

ASK_SERVICE = (
    "Hansı xidmət üçün yazılmaq istəyirsiniz? Bilmirsinizsə, həkim müayinəsinə yaza bilərəm."
)
ASK_DAY = "Hansı gün sizə uyğundur?"
ASK_NAME = "Ad və soyadınızı deyin, zəhmət olmasa."
ASK_PHONE = "Telefon nömrənizi deyin, zəhmət olmasa."
ASK_PHONE_LOOKUP = "Qəbulu tapmaq üçün telefon nömrənizi deyin, zəhmət olmasa."
ASK_CODE = "Qəbul kodunuzu, yaxud ad və soyadınızı deyin, zəhmət olmasa."
ASK_NEW_TIME = "Qəbulu hansı gün və saata keçirək?"
UNKNOWN = "Bu barədə məlumatım yoxdur. İstəsəniz, sizi əməkdaşımıza yönləndirim."
_FINISHED = (
    "Qeyd olundunuz",
    "Qəbulunuz dəyişdirildi",
    "Qəbulunuz ləğv edildi",
    "heç nəyi dəyişmədim",
)

_PHONE = re.compile(r"(?:\+?994|0)[\s-]?\d{2}(?:[\s-]?\d){7}")
_MONTH_KEYS = [fold(m) for m in MONTHS]
_DAY_KEYS = sorted(((fold(name), i) for i, name in enumerate(WEEKDAYS)), key=lambda x: -len(x[0]))


@dataclass
class _Facts:
    intent: str | None = None
    service: Service | None = None
    doctor: Doctor | None = None
    day: date | None = None
    at: time | None = None
    name: str | None = None
    phone: str | None = None
    code: str | None = None
    latest_added: bool = False


class OfflineRules:
    name = "offline-rules"

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        assert request.now is not None
        facts = _collect(request)
        last = fold(request.history[-1].text)
        if request.exchanges:
            exchange = request.exchanges[-1]
            step = _after_tool(exchange.request.calls[-1], exchange.results[-1], facts)
        else:
            step = _first_step(request, facts, last)
        yield TextDelta(step) if isinstance(step, str) else ToolCalls([step])


# --- Decisions ----------------------------------------------------------------


def _first_step(request: LLMRequest, facts: _Facts, last: str) -> str | ToolCall:
    question = request.history[-1].text
    if re.search(r"\b(emekdas|operator|insanla|adamla|canli|sikayet|mudir)", last):
        return ToolCall(
            "handoff_to_human",
            {"reason": question, "phone": facts.phone, "patient_name": facts.name},
        )
    if re.search(r"\b(qiymet|neceye|necey|nece manat|ne qeder)", last) and (
        service := _service(last, request.services)
    ):
        return ToolCall("get_service_price", {"service_id": service.id})
    if last in {"salam", "salam aleykum", "sabahiniz xeyir"}:
        return "Salam! Sizə necə kömək edə bilərəm?"
    if re.fullmatch(r"(cox )?(sag olun?|sagol|tesekkur\w*)( \w+)?", last):
        return "Dəyməz. Sağlam qalın!"
    if facts.intent in ("cancel", "reschedule"):
        if not facts.phone:
            return ASK_PHONE_LOOKUP
        if not (facts.code or facts.name):
            return ASK_CODE
        return ToolCall(
            "find_my_appointments",
            {"phone": facts.phone, "code": facts.code, "full_name": facts.name},
        )
    if facts.intent == "book" and (facts.latest_added or not question.rstrip().endswith("?")):
        return _booking_step(facts)
    return ToolCall("search_faq", {"question": question})


def _booking_step(facts: _Facts) -> str | ToolCall:
    if facts.service is None:
        return ASK_SERVICE
    if facts.day is None:
        return ASK_DAY
    args: dict[str, Any] = {"service_id": facts.service.id, "date_from": facts.day.isoformat()}
    if facts.doctor:
        args["doctor_id"] = facts.doctor.id
    if facts.at:
        args["preferred_time"] = f"{facts.at:%H:%M}"
    return ToolCall("find_slots", args)


def _after_tool(call: ToolCall, result: dict[str, Any], facts: _Facts) -> str | ToolCall:
    if "error" in result:
        options = _slot_text(result.get("slots", []))
        return f"{result['error']} {options}".strip()
    if call.name == "get_service_price":
        return f"{result['service']}: {result['price']}. Yekun qiyməti müayinədən sonra həkim təsdiqləyir."
    if call.name == "search_faq":
        return result["answers"][0]["answer"] if result["found"] else UNKNOWN
    if call.name == "find_slots":
        return _after_slots(result, facts)
    if call.name == "find_my_appointments":
        return _after_lookup(result, facts)
    return UNKNOWN


def _after_slots(result: dict[str, Any], facts: _Facts) -> str | ToolCall:
    slots = result["slots"]
    if not slots:
        later = _slot_text(result.get("next_available", []))
        return f"Həmin gün boş vaxt yoxdur. {later}".strip()
    if facts.at is None or not result.get("requested_time_available"):
        prefix = "Həmin saat boş deyil. " if facts.at else ""
        return prefix + _slot_text(slots)
    if facts.name is None:
        return ASK_NAME
    if facts.phone is None:
        return ASK_PHONE
    assert facts.service is not None
    slot = slots[0]
    return ToolCall(
        "prepare_booking",
        {
            "service_id": facts.service.id,
            "doctor_id": slot["doctor_id"],
            "day": slot["day"],
            "start_time": slot["time"],
            "patient_name": facts.name,
            "phone": facts.phone,
        },
    )


def _after_lookup(result: dict[str, Any], facts: _Facts) -> str | ToolCall:
    if not result["found"]:
        return "Bu məlumatla qəbul tapmadım. Nömrəni və kodu yoxlayıb bir daha deyin."
    code = result["appointments"][0]["code"]
    if facts.intent == "cancel":
        return ToolCall("prepare_cancellation", {"code": code})
    if facts.day and facts.at:
        return ToolCall(
            "prepare_reschedule",
            {"code": code, "new_day": facts.day.isoformat(), "new_start_time": f"{facts.at:%H:%M}"},
        )
    return ASK_NEW_TIME


def _slot_text(slots: list[dict[str, str]]) -> str:
    if not slots:
        return ""
    first = slots[0]
    same = [s["time"] for s in slots if (s["day"], s["doctor"]) == (first["day"], first["doctor"])]
    return f"{first['doctor']} üçün {first['day_name']} günü boş vaxtlar: {', '.join(same[:3])}. Hansı uyğundur?"


# --- Understanding ------------------------------------------------------------


def _collect(request: LLMRequest) -> _Facts:
    """Read the details from every message since the last finished change."""
    history = request.history
    start = max(
        (
            i + 1
            for i, t in enumerate(history)
            if t.role == "assistant" and any(m in t.text for m in _FINISHED)
        ),
        default=0,
    )
    facts = _Facts()
    for i in range(start, len(history)):
        if history[i].role == "user":
            previous = history[i - 1].text if i > 0 and history[i - 1].role == "assistant" else ""
            facts.latest_added = _read_message(history[i], previous, facts, request)
    return facts


def _read_message(turn: ChatTurn, previous: str, facts: _Facts, request: LLMRequest) -> bool:
    assert request.now is not None
    before = vars(facts).copy()
    text = turn.text
    if phone := _PHONE.search(text):
        facts.phone = normalize_phone(phone.group())
        text = text.replace(phone.group(), " ")
    if code := re.search(r"(?<!\d)\d{6}(?!\d)", text):
        facts.code = code.group()
        text = text.replace(code.group(), " ")
    folded = fold(text)
    if re.search(r"\blegv", folded):
        facts.intent = "cancel"
    elif re.search(r"\b(deyis|kocur|kecir)", folded) and facts.intent != "book":
        facts.intent = "reschedule"
    elif (
        re.search(r"\b(yazil|yazdir|qebula|qebul et|novbe|gelmek isteyirem)", folded)
        and "?" not in turn.text[-1:]
    ):
        facts.intent = facts.intent or "book"
    if facts.intent != "cancel":
        facts.day = parse_day(folded, request.now.date()) or facts.day
        facts.at = parse_time(folded) or facts.at
    facts.doctor = _doctor(folded, request.doctors) or facts.doctor
    if service := _service(folded, request.services):
        facts.service = service
    if name := _name(text, previous):
        facts.name = name
    if (
        facts.service is None
        and previous == ASK_SERVICE
        and re.search(r"\b(bilmirem|muayine|bilmedim)", folded)
    ):
        facts.service = next((s for s in request.services if s.id == "consultation"), None)
    return vars(facts) != {**before, "latest_added": facts.latest_added}


def _service(folded: str, services: list[Service]) -> Service | None:
    """Longest alias whose every word appears as a word prefix."""
    words = folded.split()
    best: tuple[int, Service] | None = None
    for service in services:
        for alias in [service.name, *service.aliases]:
            parts = [p[:6] for p in fold(alias).split()]
            if all(any(w.startswith(p) for w in words) for p in parts) and (
                best is None or len("".join(parts)) > best[0]
            ):
                best = (len("".join(parts)), service)
    return best[1] if best else None


def _doctor(folded: str, doctors: list[Doctor]) -> Doctor | None:
    words = folded.split()
    for doctor in doctors:
        if any(w.startswith(fold(p)) for p in doctor.full_name.split()[1:] for w in words):
            return doctor
    return None


def _name(text: str, previous: str) -> str | None:
    match = re.search(r"\b[Aa]dım\s+([^\W\d_]+\s+[^\W\d_]+)", text)
    if match:
        return match.group(1)
    if "soyad" in previous:
        words = re.findall(r"[^\W\d_]+", text)
        if len(words) == 2:
            return " ".join(words)
    return None


def parse_day(folded: str, today: date) -> date | None:
    if re.search(r"\bbirisi gun", folded):
        return today + timedelta(days=2)
    if re.search(r"\bsabah(?!iniz)", folded):
        return today + timedelta(days=1)
    if re.search(r"\bbu gun", folded):
        return today
    if match := re.search(rf"\b(\d{{1,2}})(?: \w{{1,3}})? ({'|'.join(_MONTH_KEYS)})", folded):
        month = _MONTH_KEYS.index(match.group(2)) + 1
        try:
            day = date(today.year, month, int(match.group(1)))
            return day if day >= today else day.replace(year=today.year + 1)
        except ValueError:
            return None
    for key, weekday in _DAY_KEYS:
        if re.search(rf"\b{key}", folded):
            return today + timedelta(days=(weekday - today.weekday()) % 7 or 7)
    return None


def parse_time(folded: str) -> time | None:
    match = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)", folded) or re.search(
        r"\bsaat (\d{1,2})()\b", folded
    )
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if 1 <= hour < 8:  # "saat 3" in a clinic means 15:00
        hour += 12
    return time(hour, minute) if hour < 24 else None
