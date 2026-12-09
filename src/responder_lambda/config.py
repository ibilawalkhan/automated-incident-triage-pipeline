from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class EvidenceConfig(BaseSettings):
    """Bound AWS evidence retrieval to control cost and data exposure."""

    model_config = SettingsConfigDict(
        env_prefix="EVIDENCE_",
        extra="ignore",
        frozen=True,
    )

    log_window_minutes: int = Field(default=15, gt=0)
    metric_window_minutes: int = Field(default=15, gt=0)
    window_after_minutes: int = Field(default=5, ge=0)
    max_log_events: int = Field(default=200, gt=0)

    max_log_evidence_bytes: int = Field(
        default=16_000,
        gt=0,
        validation_alias="EVIDENCE_MAX_LOG_BYTES",
    )

    @classmethod
    def from_env(cls) -> "EvidenceConfig":
        """Preserve the existing configuration loading interface."""
        return cls()


class AIProviderConfig(BaseSettings):
    """Configure AI provider selection and model resource limits."""

    model_config = SettingsConfigDict(
        env_prefix="AI_",
        extra="ignore",
        frozen=True,
    )

    provider: Literal["openai", "bedrock", "anthropic"] = "openai"

    model: str = Field(
        default="gpt-4.1-mini",
        min_length=1,
    )

    temperature: float = Field(
        default=0.0,
        ge=0.0,
        le=2.0,
    )

    max_input_tokens: int = Field(
        default=12_000,
        gt=0,
    )

    max_output_tokens: int = Field(
        default=2_000,
        gt=0,
    )

    openai_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="OPENAI_API_KEY",
    )
