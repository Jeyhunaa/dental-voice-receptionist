"""LiveKit access tokens. Each token opens one room and dispatches the receptionist to it."""

from datetime import timedelta
from uuid import UUID

from receptionist.config import Settings, secret

AGENT_NAME = "receptionist"


class VoiceUnavailable(Exception):
    """The optional voice packages are not installed."""


def missing_voice_settings(settings: Settings) -> list[str]:
    return settings.missing_voice_settings


def create_voice_token(settings: Settings, conversation_id: UUID) -> str:
    try:
        from livekit import api
    except ImportError as exc:
        raise VoiceUnavailable('Install the voice extra: pip install -e ".[voice]"') from exc
    room = f"call-{conversation_id}"
    return (
        api.AccessToken(settings.livekit_api_key, secret(settings.livekit_api_secret))
        .with_identity(f"caller-{conversation_id}")
        .with_ttl(timedelta(minutes=15))
        .with_grants(
            api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True)
        )
        .with_room_config(
            api.RoomConfiguration(
                empty_timeout=30,
                max_participants=3,
                agents=[
                    api.RoomAgentDispatch(agent_name=AGENT_NAME, metadata=str(conversation_id))
                ],
            )
        )
        .to_jwt()
    )
