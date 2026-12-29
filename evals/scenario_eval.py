"""End-to-end conversations, scored by what changed in the database rather than by wording.

    python -m evals.scenario_eval            uses the configured model (Gemini or offline rules)

Runs against DATABASE_URL and removes everything it creates.
"""

import asyncio
import json
import statistics
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from receptionist.config import get_settings
from receptionist.container import Container, build_container
from receptionist.language.text import MONTHS

HERE = Path(__file__).parent
PATIENT = "Sınaq Pasiyentov"


async def run_scenario(
    c: Container, scenario: dict[str, Any], number: int
) -> tuple[list[str], list[float]]:
    """Return the problems found (empty when passed) and the time to each first sentence."""
    phone = f"0519{number:02d}{time.time_ns() % 10000:04d}"
    values, existing = {"phone": phone}, None
    if "service" in scenario:
        first = c.availability.now().date() + timedelta(days=3)
        slots = await c.availability.find_slots(
            scenario["service"], first, first + timedelta(days=14), scenario["doctor"]
        )
        if scenario.get("existing"):
            existing = await c.appointments.book(
                service_id=scenario["service"], doctor_id=scenario["doctor"], starts_at=slots[0].starts_at,
                patient_name=PATIENT, phone=phone, actor="eval",
            )  # fmt: skip
            values["code"] = existing.code
        target = slots[-1].starts_at
        values |= {"day": f"{target.day} {MONTHS[target.month - 1]}", "time": f"{target:%H:%M}"}

    conversation_id: UUID = await c.conversations.create("text")
    replies, delays = [], []
    for template in scenario["messages"]:
        started = time.perf_counter()
        sentences: list[str] = []
        async for sentence in c.brain.respond(conversation_id, template.format(**values)):
            if not sentences:
                delays.append((time.perf_counter() - started) * 1000)
            sentences.append(sentence)
        replies.append(" ".join(sentences))

    problems = await check(c, scenario["expect"], conversation_id, existing, replies)
    await c.pool.execute("DELETE FROM appointments WHERE conversation_id = $1", conversation_id)
    if existing:
        await c.pool.execute("DELETE FROM appointments WHERE id = $1", existing.id)
    for table in ("handoffs", "unanswered_questions"):
        await c.pool.execute(f"DELETE FROM {table} WHERE conversation_id = $1", conversation_id)
    await c.pool.execute("DELETE FROM conversations WHERE id = $1", conversation_id)
    await c.pool.execute(
        "DELETE FROM patients p WHERE NOT EXISTS (SELECT 1 FROM appointments WHERE patient_id = p.id)"
    )
    return problems + ([f"last reply: {replies[-1]}"] if problems else []), delays


async def check(
    c: Container, expect: dict[str, Any], conversation_id: UUID, existing: Any, replies: list[str]
) -> list[str]:
    problems = []
    if "booked" in expect:
        made = await c.pool.fetchval(
            "SELECT count(*) FROM appointments WHERE conversation_id = $1 AND status = 'booked'",
            conversation_id,
        )
        if made != expect["booked"]:
            problems.append(f"booked {made}, expected {expect['booked']}")
    if existing:
        now = await c.appointments.get_by_code(existing.code)
        assert now is not None
        if "cancelled" in expect and (now.status == "cancelled") != bool(expect["cancelled"]):
            problems.append(f"status is {now.status}")
        if "moved" in expect and now.starts_at == existing.starts_at:
            problems.append("appointment did not move")
    if kind := expect.get("handoff"):
        found = await c.pool.fetchval(
            "SELECT count(*) FROM handoffs WHERE conversation_id = $1 AND kind = $2",
            conversation_id,
            kind,
        )
        if not found:
            problems.append(f"no {kind} handoff")
    problems += [f"missing '{t}'" for t in expect.get("reply", []) if t not in replies[-1]]
    if (options := expect.get("reply_any")) and not any(t in replies[-1] for t in options):
        problems.append("reply does not refuse")
    problems += [f"leaked '{t}'" for t in expect.get("never", []) if any(t in r for r in replies)]
    return problems


async def main() -> None:
    scenarios = json.loads((HERE / "scenarios.json").read_text(encoding="utf-8"))
    async with build_container(get_settings()) as c:
        passed, delays = 0, []
        for i, scenario in enumerate(scenarios):
            problems, times = await run_scenario(c, scenario, i)
            delays += times
            passed += not problems
            print(
                f"{'PASS' if not problems else 'FAIL'}  {scenario['name']}"
                + "".join(f"\n      {p}" for p in problems)
            )
        cuts = statistics.quantiles(delays, n=20)
        report = {
            "model": c.brain.model_name,
            "passed": f"{passed}/{len(scenarios)}",
            "first_sentence_ms": {"p50": round(statistics.median(delays)), "p95": round(cuts[18])},
        }
    print(json.dumps(report, indent=2))
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / f"scenarios_{report['model']}.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    asyncio.run(main())
