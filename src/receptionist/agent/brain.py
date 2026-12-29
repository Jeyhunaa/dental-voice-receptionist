"""The receptionist's decision loop, shared by text chat, voice, tests and evaluation.

Order of every turn: safety rules, then confirmation of a pending change, then the language
model with tools. Generated sentences pass the output guard before they are returned.
"""

import asyncio
import logging
import time
import weakref
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from receptionist.agent import prompts
from receptionist.agent.guard import OutputGuard
from receptionist.agent.llm import (
    ChatTurn,
    LLMClient,
    LLMError,
    LLMRequest,
    TextDelta,
    ToolCalls,
    ToolExchange,
)
from receptionist.agent.safety import ADVICE_REPLY, check_message
from receptionist.agent.tools import Toolbox, ToolContext
from receptionist.config import Settings
from receptionist.language.speech import split_sentences
from receptionist.language.text import is_clear_no, is_clear_yes
from receptionist.models import ConversationState
from receptionist.services.clinic import ClinicService
from receptionist.services.conversations import ConversationService
from receptionist.services.handoff import HandoffKind, HandoffService

log = logging.getLogger(__name__)

MAX_STEPS = 6
KEEP_TOOL_RESULTS = 5
TECHNICAL_REPLY = "Bağışlayın, hazırda texniki problem var. Zəhmət olmasa, bir azdan yenidən cəhd edin və ya klinikaya zəng edin."
NOT_UNDERSTOOD = "Bağışlayın, tam anlamadım. Zəhmət olmasa, bir daha deyin."
_BLOCKED_REPLIES = {
    "medicine": ADVICE_REPLY,
    "false_confirmation": "Hələ heç bir dəyişiklik etməmişəm. Zəhmət olmasa, istədiyiniz gün və saatı bir daha deyin.",
}
_UNVERIFIED = "Bu məlumatı dəqiq təsdiqləyə bilmirəm. İstəsəniz, sizi əməkdaşımıza yönləndirim."


@dataclass
class _Turn:
    context: ToolContext
    text: str
    history: list[ChatTurn]
    meta: dict[str, Any] = field(default_factory=dict)
    results: list[dict[str, Any]] = field(default_factory=list)

    @property
    def state(self) -> ConversationState:
        return self.context.state


class ReceptionistBrain:
    def __init__(
        self,
        settings: Settings,
        llm: LLMClient,
        toolbox: Toolbox,
        clinic: ClinicService,
        conversations: ConversationService,
        handoffs: HandoffService,
    ) -> None:
        self._settings = settings
        self._llm = llm
        self._toolbox = toolbox
        self._clinic = clinic
        self._conversations = conversations
        self._handoffs = handoffs
        self._locks: weakref.WeakValueDictionary[UUID, asyncio.Lock] = weakref.WeakValueDictionary()

    @property
    def model_name(self) -> str:
        return self._llm.name

    async def respond(self, conversation_id: UUID, text: str) -> AsyncGenerator[str, None]:
        """Process one caller message and yield the reply sentence by sentence."""
        lock = self._locks.setdefault(conversation_id, asyncio.Lock())
        async with lock:
            started = time.perf_counter()
            spoken: list[str] = []
            turn: _Turn | None = None
            finished = False
            try:
                turn = await self._begin(conversation_id, text)
                async for sentence in self._reply(turn):
                    if not spoken:
                        turn.meta["first_sentence_ms"] = round(
                            (time.perf_counter() - started) * 1000
                        )
                    spoken.append(sentence)
                    yield sentence
                finished = True
            except Exception:
                log.exception("turn failed", extra={"conversation_id": str(conversation_id)})
                finished = True
                if turn:
                    turn.meta["error"] = True
                spoken.append(TECHNICAL_REPLY)
                yield TECHNICAL_REPLY
            finally:
                if turn:
                    turn.meta["total_ms"] = round((time.perf_counter() - started) * 1000)
                    turn.meta["interrupted"] = not finished
                    # Shielded: an interruption must not lose what was already decided.
                    await asyncio.shield(self._finish(turn, spoken, finished))

    async def readback_interrupted(self, conversation_id: UUID) -> None:
        """The caller spoke over a read-back, so the next "yes" must not confirm it."""
        state = await self._conversations.load_state(conversation_id)
        if state.pending and state.pending.armed:
            state.pending.armed = False
            await self._conversations.save_state(conversation_id, state)

    async def _begin(self, conversation_id: UUID, text: str) -> _Turn:
        state = await self._conversations.load_state(conversation_id)
        past = await self._conversations.messages(conversation_id)
        await self._conversations.add_message(conversation_id, "user", text)
        history = [ChatTurn(m["role"], m["content"]) for m in past] + [ChatTurn("user", text)]
        return _Turn(ToolContext(conversation_id, state), text, history, {"model": self._llm.name})

    async def _finish(self, turn: _Turn, spoken: list[str], finished: bool) -> None:
        state = turn.state
        if not finished and state.pending:
            state.pending.armed = False
        state.tool_results = (state.tool_results + turn.results)[-KEEP_TOOL_RESULTS:]
        try:
            await self._conversations.save_state(turn.context.conversation_id, state)
            if spoken:
                await self._conversations.add_message(
                    turn.context.conversation_id, "assistant", " ".join(spoken), turn.meta
                )
        except Exception:
            log.exception("could not store the turn")

    async def _reply(self, turn: _Turn) -> AsyncIterator[str]:
        if decision := check_message(turn.text):
            turn.meta["safety"] = decision.kind
            if turn.state.pending:
                turn.state.pending.armed = False
            if decision.kind == "emergency":
                await self._record_handoff(turn, "emergency", turn.text)
            yield decision.reply
            return

        if reply := await self._handle_pending(turn):
            yield reply
            return

        async for sentence in self._converse(turn):
            yield sentence

    async def _handle_pending(self, turn: _Turn) -> str | None:
        """Commit, drop or re-read the pending change. Returns None if the model should answer."""
        state, action = turn.state, turn.state.pending
        if action is None:
            return None
        age = self._now() - action.created_at
        if age > timedelta(minutes=self._settings.confirmation_ttl_minutes):
            state.pending = None
            return None
        armed, action.armed = action.armed, False
        if is_clear_yes(turn.text, cancelling=action.kind == "cancel"):
            if not armed:  # the yes may answer something else, so read the change back again
                action.armed = True
                return self._toolbox.confirmation_text(action)
            state.pending = None
            turn.meta["committed"] = action.kind
            # Shielded: a hang-up in this moment must not leave a half-finished booking.
            return await asyncio.shield(self._toolbox.commit(action, turn.context))
        if is_clear_no(turn.text):
            state.pending = None
            return "Yaxşı, heç nəyi dəyişmədim. Başqa vaxta baxım, yoxsa başqa sualınız var?"
        return None

    async def _converse(self, turn: _Turn) -> AsyncIterator[str]:
        services, doctors = await self._clinic.services(), await self._clinic.doctors()
        names = [d.full_name for d in doctors]
        now = self._now()
        system = prompts.build_system_prompt(now, services, doctors, turn.state)
        exchanges: list[ToolExchange] = []
        said_something = corrected = False

        for _ in range(MAX_STEPS):
            request = LLMRequest(
                system, turn.history, exchanges, self._toolbox.specs, services, doctors, now
            )
            guard = OutputGuard(
                [r["result"] for r in turn.state.tool_results + turn.results], turn.text, names
            )
            calls: ToolCalls | None = None
            problem: str | None = None
            try:
                async with aclosing(self._sentences(request)) as items:
                    async for item in items:
                        if isinstance(item, ToolCalls):
                            calls = item
                        elif problem := guard.violation(item):
                            break
                        else:
                            said_something = True
                            yield item
            except LLMError:
                turn.meta["error"] = True
                await self._record_handoff(
                    turn, "technical", "Dil modeli cavab vermədi. Son mesaj: " + turn.text
                )
                yield TECHNICAL_REPLY
                return

            if problem:
                log.warning("sentence blocked", extra={"reason": problem})
                turn.meta.setdefault("blocked", []).append(problem)
                if not corrected and not said_something:
                    corrected = True
                    system += (
                        f"\n\nCORRECTION: your draft was blocked ({problem}). Use tools for facts, "
                        "and never claim that a change was saved."
                    )
                    continue
                yield _BLOCKED_REPLIES.get(problem, _UNVERIFIED)
                return

            if calls is None:
                if not said_something:
                    yield NOT_UNDERSTOOD
                return

            results: list[dict[str, Any]] = []
            for call in calls.calls:
                outcome = await self._toolbox.run(call.name, call.args, turn.context)
                turn.meta.setdefault("tools", []).append(call.name)
                turn.results.append(
                    {"tool": call.name, "args": call.args, "result": outcome.result}
                )
                results.append(outcome.result)
                if outcome.reply:
                    yield outcome.reply
                    return
            exchanges.append(ToolExchange(calls, results))

        log.warning("tool loop limit reached")
        yield _UNVERIFIED

    async def _sentences(self, request: LLMRequest) -> AsyncGenerator[str | ToolCalls, None]:
        buffer = ""
        async for event in self._llm.stream(request):
            if isinstance(event, TextDelta):
                complete, buffer = split_sentences(buffer + event.text)
                for sentence in complete:
                    yield sentence
            else:
                if buffer.strip():
                    yield buffer.strip()
                    buffer = ""
                yield event
        if buffer.strip():
            yield buffer.strip()

    async def _record_handoff(self, turn: _Turn, kind: HandoffKind, reason: str) -> None:
        try:
            await self._handoffs.create(
                kind,
                reason,
                conversation_id=turn.context.conversation_id,
                patient_name=turn.state.patient_name,
                phone=turn.state.phone,
            )
        except Exception:
            log.exception("could not record handoff")

    def _now(self) -> datetime:
        return datetime.now(self._settings.tz)
