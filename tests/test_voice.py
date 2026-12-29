"""The voice adapter inside a real LiveKit AgentSession, with a fake speech engine.

No network is used: text goes in where speech recognition would deliver it, and the fake engine
records exactly what would be spoken.
"""

import asyncio
from collections.abc import AsyncIterator
from uuid import UUID

import pytest
from conftest import make_settings

from receptionist.agent.prompts import GREETING
from receptionist.container import Container
from receptionist.language.speech import speakable
from receptionist.models import Slot

pytest.importorskip("livekit.agents")
from livekit import rtc  # noqa: E402
from livekit.agents import AgentSession, APIConnectOptions, APIStatusError, tts, utils  # noqa: E402
from livekit.agents.voice import io  # noqa: E402

from receptionist.api.voice_token import create_voice_token  # noqa: E402
from receptionist.voice.worker import (  # noqa: E402
    VoiceReceptionist,
    attach_events,
    create_session,
    recognition_terms,
)


class FakeStream(tts.ChunkedStream):
    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        output_emitter.initialize(
            request_id=utils.shortuuid(), sample_rate=24000, num_channels=1, mime_type="audio/pcm"
        )
        output_emitter.push(bytes(4800))
        output_emitter.flush()


class FakeTTS(tts.TTS):
    def __init__(self) -> None:
        super().__init__(
            capabilities=tts.TTSCapabilities(streaming=False), sample_rate=24000, num_channels=1
        )
        self.spoken: list[str] = []

    def synthesize(self, text: str, *, conn_options=None) -> FakeStream:  # noqa: ANN001
        self.spoken.append(text)
        return FakeStream(
            tts=self, input_text=text, conn_options=conn_options or APIConnectOptions()
        )


class Speaker(io.AudioOutput):
    """Plays instantly."""

    def __init__(self) -> None:
        super().__init__(
            label="test", capabilities=io.AudioOutputCapabilities(pause=False), sample_rate=24000
        )
        self.seconds = 0.0

    async def capture_frame(self, frame: rtc.AudioFrame) -> None:
        await super().capture_frame(frame)
        self.seconds += frame.duration

    def flush(self) -> None:
        super().flush()
        if self.seconds:
            played, self.seconds = self.seconds, 0.0
            asyncio.get_running_loop().call_soon(
                lambda: self.on_playback_finished(playback_position=played, interrupted=False)
            )

    def clear_buffer(self) -> None:
        pass


@pytest.fixture
async def call(container: Container) -> AsyncIterator[tuple[AgentSession, FakeTTS, UUID]]:
    conversation_id = await container.conversations.create("voice")
    engine = FakeTTS()
    session: AgentSession = AgentSession(tts=engine, vad=None)
    session.output.audio = Speaker()
    attach_events(session, container, conversation_id)
    await session.start(VoiceReceptionist(container, conversation_id), record=False)
    yield session, engine, conversation_id
    await session.aclose()


async def test_booking_by_voice(
    container: Container, call: tuple[AgentSession, FakeTTS, UUID], slot: Slot
) -> None:
    session, engine, conversation_id = call
    day = f"{slot.starts_at:%d}".lstrip("0")
    month = [
        "yanvar",
        "fevral",
        "mart",
        "aprel",
        "may",
        "iyun",
        "iyul",
        "avqust",
        "sentyabr",
        "oktyabr",
        "noyabr",
        "dekabr",
    ]
    for said in (
        f"Dr. Aysel Məmmədovaya diş təmizləməyə {day} {month[slot.starts_at.month - 1]} yazılmaq istəyirəm",
        f"saat {slot.starts_at:%H:%M}",
        "Leyla Həsənova",
        "050 111 22 33",
        "Bəli",
    ):
        await asyncio.wait_for(session.run(user_input=said), 10)

    made = (await container.appointments.list_upcoming())[0]
    assert (made.starts_at, made.patient_name) == (slot.starts_at, "Leyla Həsənova")

    spoken = " ".join(engine.spoken)
    assert "Qeyd olundunuz: doktor Aysel" in spoken
    assert not any(c.isdigit() for c in spoken)  # every number was turned into words

    messages = await container.conversations.messages(conversation_id)
    assert messages[0]["content"] == GREETING
    assert made.code in messages[-1]["content"]  # the stored transcript keeps digits


async def test_emergency_by_voice(
    container: Container, call: tuple[AgentSession, FakeTTS, UUID]
) -> None:
    session, engine, _ = call
    await asyncio.wait_for(session.run(user_input="Nəfəs ala bilmirəm"), 10)
    assert "yüz üç nömrəsinə" in " ".join(engine.spoken)


async def test_real_session_configuration_is_accepted(container: Container) -> None:
    """Builds both speech setups with dummy keys to catch invalid options. Nothing is sent."""
    terms = await recognition_terms(container)
    assert "Aysel Məmmədova" in terms
    azure = make_settings(azure_speech_key="dummy", azure_speech_region="westeurope")
    for settings, detection in ((make_settings(soniox_api_key="dummy"), "stt"), (azure, "vad")):
        options = create_session(settings, terms).options.turn_handling
        assert options["preemptive_generation"]["enabled"] is False
        assert options["turn_detection"] == detection


def test_speech_provider_choice() -> None:
    livekit = {"livekit_api_key": "devkey", "livekit_api_secret": "s" * 40}
    both = make_settings(
        soniox_api_key="x", azure_speech_key="y", azure_speech_region="westeurope", **livekit
    )
    assert (both.resolved_speech, both.voice_configured) == ("azure", True)
    no_region = make_settings(azure_speech_key="y", **livekit)
    assert no_region.missing_voice_settings == ["AZURE_SPEECH_REGION"]
    assert make_settings(soniox_api_key="x", **livekit).voice_configured


def test_spoken_text_is_safe_inside_xml() -> None:
    assert speakable("Leyla & <b>Aysel") == "Leyla və  b Aysel"


def test_voice_token_dispatches_the_receptionist() -> None:
    import base64
    import json
    from uuid import uuid4

    conversation_id = uuid4()
    settings = make_settings(livekit_api_key="devkey", livekit_api_secret="s" * 40)
    payload = create_voice_token(settings, conversation_id).split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["video"]["room"] == f"call-{conversation_id}"
    assert claims["roomConfig"]["agents"][0]["metadata"] == str(conversation_id)


async def test_speech_failure_alerts_staff_and_leaves_the_call(container: Container) -> None:
    """For example an empty Soniox balance: the caller must not be left waiting in silence."""

    class BrokenStream(FakeStream):
        async def _run(self, output_emitter: tts.AudioEmitter) -> None:
            raise APIStatusError("balance exhausted", status_code=402)

    class BrokenTTS(FakeTTS):
        def synthesize(self, text: str, *, conn_options=None) -> FakeStream:  # noqa: ANN001
            return BrokenStream(tts=self, input_text=text, conn_options=conn_options)

    conversation_id = await container.conversations.create("voice")
    left = asyncio.Event()
    session: AgentSession = AgentSession(tts=BrokenTTS(), vad=None)
    session.output.audio = Speaker()
    attach_events(session, container, conversation_id, leave_call=left.set)
    await session.start(VoiceReceptionist(container, conversation_id), record=False)
    for _ in range(6):  # LiveKit tolerates a few failures before it gives up
        if left.is_set():
            break
        session.say("Salam")
        await asyncio.sleep(0.3)
    await asyncio.wait_for(left.wait(), 5)
    assert [h["kind"] for h in await container.handoffs.list_all()] == ["technical"]
