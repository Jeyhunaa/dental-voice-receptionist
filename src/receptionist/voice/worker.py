"""LiveKit voice worker: Azure or Soniox hears and speaks, the shared brain decides.

    python -m receptionist.voice.worker dev      # development
    python -m receptionist.voice.worker start    # production

LiveKit handles audio, end-of-turn detection and interruptions. It never decides what to say:
`llm_node` hands each finished caller turn to the same ReceptionistBrain that text chat uses.
"""

import asyncio
import logging
from collections.abc import AsyncIterable, AsyncIterator, Callable, Coroutine
from contextlib import AsyncExitStack
from typing import Any
from uuid import UUID

from livekit import rtc
from livekit.agents import Agent, AgentServer, AgentSession, JobContext, ModelSettings, cli, llm
from livekit.agents.voice import CloseEvent, ConversationItemAddedEvent, UserStateChangedEvent
from livekit.plugins import azure, silero, soniox

from receptionist.agent.prompts import GREETING
from receptionist.api.voice_token import AGENT_NAME
from receptionist.config import Settings, get_settings, secret
from receptionist.container import Container, build_container
from receptionist.language.speech import speakable
from receptionist.logging_setup import setup_logging

log = logging.getLogger(__name__)
MAX_CALL_SECONDS = 15 * 60
ARE_YOU_THERE = "Məni eşidirsiniz?"


class _BrainOnly(llm.LLM):
    """LiveKit needs a model object to run turns. All generation happens in `llm_node` instead."""

    def chat(self, **_: Any) -> llm.LLMStream:
        raise NotImplementedError("replies come from ReceptionistBrain")


class VoiceReceptionist(Agent):
    def __init__(self, container: Container, conversation_id: UUID) -> None:
        super().__init__(instructions="", llm=_BrainOnly())
        self._container = container
        self._conversation_id = conversation_id

    async def on_enter(self) -> None:
        await self._container.conversations.add_message(
            self._conversation_id, "assistant", GREETING
        )
        self.session.say(GREETING)

    async def llm_node(
        self, chat_ctx: llm.ChatContext, tools: list[llm.Tool], model_settings: ModelSettings
    ) -> AsyncIterator[str]:
        text = next(
            (m.text_content for m in reversed(chat_ctx.messages()) if m.role == "user"), None
        )
        if not text or not text.strip():
            return
        reply = self._container.brain.respond(self._conversation_id, text[:500])
        try:
            async for sentence in reply:
                yield sentence + " "
        finally:
            await reply.aclose()

    def tts_node(
        self, text: AsyncIterable[str], model_settings: ModelSettings
    ) -> (
        AsyncIterable[rtc.AudioFrame]
        | Coroutine[Any, Any, AsyncIterable[rtc.AudioFrame]]
        | Coroutine[Any, Any, None]
    ):
        async def spoken() -> AsyncIterator[str]:
            async for sentence in text:
                yield speakable(sentence)

        return Agent.default.tts_node(self, spoken(), model_settings)


async def recognition_terms(container: Container) -> list[str]:
    """Names and services the recogniser should expect."""
    doctors = [d.full_name.removeprefix("Dr. ") for d in await container.clinic.doctors()]
    services = await container.clinic.services()
    return doctors + [s.name for s in services] + [a for s in services for a in s.aliases]


def create_session(settings: Settings, terms: list[str]) -> AgentSession:
    if settings.resolved_speech == "azure":
        return create_azure_session(settings)
    return create_soniox_session(settings, terms)


def create_azure_session(settings: Settings) -> AgentSession:
    key, region = secret(settings.azure_speech_key), settings.azure_speech_region
    return AgentSession(
        stt=azure.STT(
            speech_key=key,
            speech_region=region,
            language="az-AZ",
            segmentation_silence_timeout_ms=600,  # the text must arrive before the turn ends
        ),
        tts=azure.TTS(
            speech_key=key,
            speech_region=region,
            voice=settings.azure_tts_voice,
            language="az-AZ",
        ),
        vad=silero.VAD.load(),
        turn_handling={
            # Azure does not promise an end-of-turn signal, so silence decides. The extra wait
            # keeps short pauses, for example inside a phone number, from ending the turn.
            "turn_detection": "vad",
            "endpointing": {"min_delay": 0.9},
            "preemptive_generation": {"enabled": False},
        },
    )


def create_soniox_session(settings: Settings, terms: list[str]) -> AgentSession:
    key = secret(settings.soniox_api_key)
    return AgentSession(
        stt=soniox.STT(
            api_key=key,
            params=soniox.STTOptions(
                model=settings.soniox_stt_model,
                language_hints=["az", "ru", "en"],
                context=soniox.ContextObject(
                    text="Phone call to a dental clinic in Baku about appointments.", terms=terms
                ),
            ),
        ),
        tts=soniox.TTS(
            api_key=key,
            model=settings.soniox_tts_model,
            voice=settings.soniox_tts_voice,
            language="az",
        ),
        turn_handling={
            # LiveKit's turn model may not cover Azerbaijani, so Soniox decides when a turn ends.
            "turn_detection": "stt",
            "endpointing": {"min_delay": 0.0},
            # A turn can change the database, so it must never run speculatively.
            "preemptive_generation": {"enabled": False},
        },
    )


def attach_events(
    session: AgentSession,
    container: Container,
    conversation_id: UUID,
    leave_call: Callable[[], None] = lambda: None,
) -> None:
    """Store timings and failures. `leave_call` runs after a speech failure, so the page can react."""
    pending: set[asyncio.Task[None]] = set()

    def run(work: Coroutine[Any, Any, Any]) -> None:
        async def guarded() -> None:
            try:
                await work
            except Exception:
                log.exception("voice event handling failed")

        task = asyncio.create_task(guarded())
        pending.add(task)
        task.add_done_callback(pending.discard)

    async def record_failure() -> None:
        try:
            await container.handoffs.create(
                "technical",
                "Səs xidməti kəsildi, zəng yarımçıq qaldı.",
                conversation_id=conversation_id,
            )
        finally:
            leave_call()

    @session.on("conversation_item_added")
    def on_item(event: ConversationItemAddedEvent) -> None:
        item = event.item
        if not isinstance(item, llm.ChatMessage):
            return
        if item.role == "assistant" and item.interrupted:
            run(container.brain.readback_interrupted(conversation_id))
        if item.metrics:
            data = {"role": item.role, "interrupted": item.interrupted, **item.metrics}
            run(container.conversations.add_voice_metrics(conversation_id, data))

    @session.on("user_state_changed")
    def on_user_state(event: UserStateChangedEvent) -> None:
        if event.new_state == "away":
            session.say(ARE_YOU_THERE)

    @session.on("close")
    def on_close(event: CloseEvent) -> None:
        if event.error:
            log.error(
                "call ended by a speech service error", extra={"error": str(event.error)[:300]}
            )
            run(record_failure())


server = AgentServer(
    ws_url=get_settings().livekit_url,
    api_key=get_settings().livekit_api_key,
    api_secret=secret(get_settings().livekit_api_secret),
)


@server.rtc_session(agent_name=AGENT_NAME)
async def handle_call(ctx: JobContext) -> None:
    settings = get_settings()
    setup_logging(settings.log_level, settings.log_json)
    conversation_id = UUID(ctx.job.metadata)
    resources = AsyncExitStack()
    container = await resources.enter_async_context(build_container(settings))

    async def close_resources() -> None:
        await resources.aclose()

    ctx.add_shutdown_callback(close_resources)

    session = create_session(settings, await recognition_terms(container))
    attach_events(
        session, container, conversation_id, leave_call=lambda: ctx.shutdown("speech service error")
    )
    # record=False: call audio is never stored.
    await session.start(VoiceReceptionist(container, conversation_id), room=ctx.room, record=False)
    log.info("call started", extra={"conversation_id": str(conversation_id)})

    async def enforce_time_limit() -> None:
        await asyncio.sleep(MAX_CALL_SECONDS)
        await session.say("Zəngin vaxtı bitdi. Sağ olun!")
        ctx.shutdown("maximum call length")

    limit = asyncio.create_task(enforce_time_limit())
    session.once("close", lambda _: limit.cancel())


if __name__ == "__main__":
    cli.run_app(server)
