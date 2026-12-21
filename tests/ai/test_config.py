import pytest
from pydantic import ValidationError

from responder_lambda.config import AIProviderConfig

RETRY_ENV_NAMES = [
    "AI_MAX_ATTEMPTS",
    "AI_RETRY_BASE_DELAY_SECONDS",
    "AI_RETRY_MAX_DELAY_SECONDS",
    "AI_ATTEMPT_TIMEOUT_SECONDS",
    "AI_MIN_ATTEMPT_SECONDS",
    "AI_FALLBACK_RESERVE_SECONDS",
    "AI_PROVIDER",
    "AI_MODEL",
    "OPENAI_API_KEY",
]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """Make sure the developer's own environment cannot change these tests."""
    for name in RETRY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


# --- defaults ---------------------------------------------------------------


def test_retry_defaults_match_the_agreed_values():
    config = AIProviderConfig()

    assert config.max_attempts == 3
    assert config.retry_base_delay_seconds == 1.0
    assert config.retry_max_delay_seconds == 8.0
    assert config.attempt_timeout_seconds == 15.0
    assert config.min_attempt_seconds == 1.0
    assert config.fallback_reserve_seconds == 5.0


def test_existing_settings_are_unchanged():
    config = AIProviderConfig()

    assert config.provider == "openai"
    assert config.model == "gpt-4.1-mini"
    assert config.temperature == 0.0
    assert config.max_input_tokens == 12_000
    assert config.max_output_tokens == 2_000
    assert config.openai_api_key is None


def test_config_is_immutable():
    with pytest.raises(ValidationError):
        AIProviderConfig().max_attempts = 9  # type: ignore[misc]


# --- environment overrides --------------------------------------------------


@pytest.mark.parametrize(
    "env_name, value, field, expected",
    [
        ("AI_MAX_ATTEMPTS", "5", "max_attempts", 5),
        ("AI_RETRY_BASE_DELAY_SECONDS", "0.5", "retry_base_delay_seconds", 0.5),
        ("AI_RETRY_MAX_DELAY_SECONDS", "20", "retry_max_delay_seconds", 20.0),
        ("AI_ATTEMPT_TIMEOUT_SECONDS", "30", "attempt_timeout_seconds", 30.0),
        ("AI_MIN_ATTEMPT_SECONDS", "2", "min_attempt_seconds", 2.0),
        ("AI_FALLBACK_RESERVE_SECONDS", "7.5", "fallback_reserve_seconds", 7.5),
    ],
)
def test_environment_variables_override_defaults(
    monkeypatch, env_name, value, field, expected
):
    monkeypatch.setenv(env_name, value)

    assert getattr(AIProviderConfig(), field) == expected


def test_constructor_arguments_work_too():
    config = AIProviderConfig(max_attempts=2, attempt_timeout_seconds=9)

    assert config.max_attempts == 2
    assert config.attempt_timeout_seconds == 9.0


# --- bad values -------------------------------------------------------------


@pytest.mark.parametrize(
    "env_name, value",
    [
        ("AI_MAX_ATTEMPTS", "0"),
        ("AI_MAX_ATTEMPTS", "-1"),
        ("AI_MAX_ATTEMPTS", "two"),
        ("AI_MAX_ATTEMPTS", "1.5"),
        ("AI_RETRY_BASE_DELAY_SECONDS", "-0.1"),
        ("AI_RETRY_BASE_DELAY_SECONDS", "nan"),
        ("AI_RETRY_BASE_DELAY_SECONDS", "inf"),
        ("AI_RETRY_MAX_DELAY_SECONDS", "-1"),
        ("AI_RETRY_MAX_DELAY_SECONDS", "inf"),
        ("AI_ATTEMPT_TIMEOUT_SECONDS", "0"),
        ("AI_ATTEMPT_TIMEOUT_SECONDS", "-5"),
        ("AI_ATTEMPT_TIMEOUT_SECONDS", "nan"),
        ("AI_ATTEMPT_TIMEOUT_SECONDS", "inf"),
        ("AI_MIN_ATTEMPT_SECONDS", "0"),
        ("AI_MIN_ATTEMPT_SECONDS", "-1"),
        ("AI_MIN_ATTEMPT_SECONDS", "nan"),
        ("AI_FALLBACK_RESERVE_SECONDS", "-1"),
        ("AI_FALLBACK_RESERVE_SECONDS", "inf"),
        ("AI_FALLBACK_RESERVE_SECONDS", "nan"),
    ],
)
def test_bad_environment_values_are_rejected(monkeypatch, env_name, value):
    monkeypatch.setenv(env_name, value)

    with pytest.raises(ValidationError):
        AIProviderConfig()


# --- boundaries -------------------------------------------------------------


def test_one_attempt_is_the_minimum():
    assert AIProviderConfig(max_attempts=1).max_attempts == 1


def test_zero_delays_and_zero_reserve_are_allowed():
    config = AIProviderConfig(
        retry_base_delay_seconds=0,
        retry_max_delay_seconds=0,
        fallback_reserve_seconds=0,
    )

    assert config.retry_base_delay_seconds == 0
    assert config.fallback_reserve_seconds == 0


def test_min_attempt_equal_to_timeout_is_allowed():
    config = AIProviderConfig(min_attempt_seconds=15, attempt_timeout_seconds=15)

    assert config.min_attempt_seconds == 15


def test_min_attempt_above_timeout_is_rejected():
    with pytest.raises(ValidationError, match="min_attempt_seconds"):
        AIProviderConfig(min_attempt_seconds=15.1, attempt_timeout_seconds=15)


def test_max_delay_equal_to_base_delay_is_allowed():
    config = AIProviderConfig(retry_base_delay_seconds=2, retry_max_delay_seconds=2)

    assert config.retry_max_delay_seconds == 2


def test_max_delay_below_base_delay_is_rejected():
    with pytest.raises(ValidationError, match="retry_max_delay_seconds"):
        AIProviderConfig(retry_base_delay_seconds=2, retry_max_delay_seconds=1.9)


def test_cross_field_check_applies_to_environment_values(monkeypatch):
    monkeypatch.setenv("AI_MIN_ATTEMPT_SECONDS", "30")

    with pytest.raises(ValidationError, match="min_attempt_seconds"):
        AIProviderConfig()


def test_overriding_only_the_base_delay_above_the_default_cap_is_rejected(monkeypatch):
    """Raising the base to 10 s without raising the 8 s cap is a mistake."""
    monkeypatch.setenv("AI_RETRY_BASE_DELAY_SECONDS", "10")

    with pytest.raises(ValidationError, match="retry_max_delay_seconds"):
        AIProviderConfig()


# --- secrets ----------------------------------------------------------------


def test_api_key_is_still_read_from_openai_api_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder-secret")

    config = AIProviderConfig()

    assert config.openai_api_key.get_secret_value() == "test-placeholder-secret"


def test_api_key_is_hidden_from_repr_and_str(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder-secret")

    config = AIProviderConfig()

    assert "test-placeholder-secret" not in repr(config)
    assert "test-placeholder-secret" not in str(config)
