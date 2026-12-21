from typing import Literal

from pydantic import Field, SecretStr, model_validator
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

    # Name of the Secrets Manager secret holding the key, used when
    # OPENAI_API_KEY is not set. See ai/openai_key.py.
    openai_secret_id: str | None = Field(
        default=None,
        validation_alias="OPENAI_SECRET_ID",
    )

    # Retry, timeout and time-budget settings used by ai/resilience.py.
    # allow_inf_nan=False rejects "nan" and "inf" from environment variables.
    max_attempts: int = Field(default=3, ge=1)

    retry_base_delay_seconds: float = Field(default=1.0, ge=0, allow_inf_nan=False)

    retry_max_delay_seconds: float = Field(default=8.0, ge=0, allow_inf_nan=False)

    attempt_timeout_seconds: float = Field(default=15.0, gt=0, allow_inf_nan=False)

    min_attempt_seconds: float = Field(default=1.0, gt=0, allow_inf_nan=False)

    # Time always held back so the evidence-only fallback can still be built.
    fallback_reserve_seconds: float = Field(default=5.0, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_retry_settings_agree(self) -> "AIProviderConfig":
        if self.min_attempt_seconds > self.attempt_timeout_seconds:
            raise ValueError(
                "min_attempt_seconds cannot exceed attempt_timeout_seconds"
            )

        if self.retry_max_delay_seconds < self.retry_base_delay_seconds:
            raise ValueError(
                "retry_max_delay_seconds cannot be below retry_base_delay_seconds"
            )

        return self
