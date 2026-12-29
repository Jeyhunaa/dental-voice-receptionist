"""Application settings, read from environment variables or a local .env file."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Core
    database_url: str = "postgresql://receptionist:receptionist@localhost:5432/receptionist"
    data_dir: Path = PROJECT_ROOT / "data"
    timezone: str = "Asia/Baku"
    log_level: str = "INFO"
    log_json: bool = True
    staff_token: SecretStr | None = None

    # Language model. "auto" uses Gemini when a key exists, otherwise the offline demo rules.
    llm_provider: Literal["auto", "gemini", "offline"] = "auto"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.8-flash"
    gemini_fallback_model: str = ""
    gemini_thinking_level: str = "low"
    gemini_base_url: str = ""
    llm_timeout_seconds: float = 12.0

    # FAQ retrieval. "none" = lexical search only; "local" adds sentence-transformers vectors.
    embedding_provider: Literal["none", "local"] = "none"
    embedding_model: str = "LocalDoc/LocRet-small"
    faq_min_lexical: float = 0.48
    faq_min_cosine: float = 0.80

    # Speech. "auto" uses Azure when its key exists, otherwise Soniox.
    speech_provider: Literal["auto", "azure", "soniox"] = "auto"
    azure_speech_key: SecretStr | None = None
    azure_speech_region: str = ""
    azure_tts_voice: str = "az-AZ-BanuNeural"
    soniox_api_key: SecretStr | None = None
    soniox_stt_model: str = "stt-rt-v6"
    soniox_tts_model: str = "tts-rt-v1-preview"
    soniox_tts_voice: str = "Maya"

    # Real-time audio
    livekit_url: str = "ws://localhost:7880"
    livekit_public_url: str = "ws://localhost:7880"
    livekit_api_key: str = ""
    livekit_api_secret: SecretStr | None = None

    # Booking rules
    slot_step_minutes: int = Field(default=30, ge=5)
    min_lead_minutes: int = Field(default=60, ge=0)
    booking_horizon_days: int = Field(default=60, ge=1)
    confirmation_ttl_minutes: int = Field(default=10, ge=1)
    max_failed_lookups: int = Field(default=3, ge=1)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def resolved_llm(self) -> Literal["gemini", "offline"]:
        if self.llm_provider != "auto":
            return self.llm_provider
        return "gemini" if secret(self.gemini_api_key) else "offline"

    @property
    def resolved_speech(self) -> Literal["azure", "soniox"]:
        if self.speech_provider != "auto":
            return self.speech_provider
        return "azure" if secret(self.azure_speech_key) else "soniox"

    @property
    def missing_voice_settings(self) -> list[str]:
        """Names of the settings that voice calls still need."""
        if self.resolved_speech == "azure":
            values = {
                "AZURE_SPEECH_KEY": secret(self.azure_speech_key),
                "AZURE_SPEECH_REGION": self.azure_speech_region,
            }
        else:
            values = {"SONIOX_API_KEY": secret(self.soniox_api_key)}
        values["LIVEKIT_API_KEY"] = self.livekit_api_key
        values["LIVEKIT_API_SECRET"] = secret(self.livekit_api_secret)
        return [name for name, value in values.items() if not value]

    @property
    def voice_configured(self) -> bool:
        return not self.missing_voice_settings


def secret(value: SecretStr | None) -> str:
    """Return the plain value of an optional secret, or an empty string."""
    return value.get_secret_value() if value else ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
