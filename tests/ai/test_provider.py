from langchain_openai import ChatOpenAI

from responder_lambda.ai.provider import (
    ProviderConfigurationError,
    get_chat_model,
)
from responder_lambda.config import AIProviderConfig


def make_config(
    *,
    provider: str = "openai",
    api_key: str | None = None,
) -> AIProviderConfig:
    """Create isolated provider configuration for unit tests."""
    return AIProviderConfig(
        provider=provider,
        model="gpt-4.1-mini",
        temperature=0.0,
        max_input_tokens=12000,
        max_output_tokens=2000,
        openai_api_key=api_key,
    )


def test_openai_provider_returns_chat_openai(monkeypatch):
    """Verify that the OpenAI provider creates a ChatOpenAI instance."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    model = get_chat_model(make_config(api_key="test-placeholder-secret"))

    assert isinstance(model, ChatOpenAI)


def test_model_configuration(monkeypatch):
    """Verify the selected model and temperature."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    model = get_chat_model(make_config(api_key="test-placeholder-secret"))

    assert model.model_name == "gpt-4.1-mini"
    assert model.temperature == 0.0


def test_output_token_limit(monkeypatch):
    """Verify that the configured output limit reaches ChatOpenAI."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    config = make_config(api_key="test-placeholder-secret")
    model = get_chat_model(config)

    assert model.max_tokens == config.max_output_tokens


def test_api_key_is_passed_to_factory(monkeypatch):
    """Verify that the configured API key reaches the model factory."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    captured = {}

    class FakeModel:
        pass

    def fake_factory(**kwargs):
        captured.update(kwargs)
        return FakeModel()

    get_chat_model(
        make_config(api_key="test-placeholder-secret"),
        model_factory=fake_factory,
    )

    assert captured["api_key"] == "test-placeholder-secret"


def test_missing_api_key_raises_configuration_error(monkeypatch):
    """Reject OpenAI initialization when credentials are missing."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    config = make_config(api_key=None)

    try:
        get_chat_model(config)
    except ProviderConfigurationError as exc:
        assert "OPENAI_API_KEY" in str(exc)
    else:
        raise AssertionError("Expected ProviderConfigurationError")


def test_fake_factory_works_without_api_key(monkeypatch):
    """Allow provider testing without real credentials."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    class FakeModel:
        pass

    def fake_factory(**kwargs):
        assert kwargs["model"] == "gpt-4.1-mini"
        assert kwargs["temperature"] == 0.0
        assert kwargs["max_completion_tokens"] == 2000
        assert "api_key" not in kwargs

        return FakeModel()

    model = get_chat_model(
        make_config(api_key=None),
        model_factory=fake_factory,
    )

    assert isinstance(model, FakeModel)


def test_factory_is_called_exactly_once(monkeypatch):
    """Ensure model construction invokes the factory only once."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    calls = []

    class FakeModel:
        pass

    def fake_factory(**kwargs):
        calls.append(kwargs)
        return FakeModel()

    get_chat_model(
        make_config(api_key=None),
        model_factory=fake_factory,
    )

    assert len(calls) == 1


def test_unsupported_provider_is_rejected(monkeypatch):
    """Reject providers that have not been implemented."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    config = make_config(provider="bedrock")

    try:
        get_chat_model(config)
    except NotImplementedError as exc:
        assert "bedrock" in str(exc)
    else:
        raise AssertionError("Expected NotImplementedError")


def test_sdk_retries_are_disabled_on_the_factory_call(monkeypatch):
    """Our own retry loop owns retries, so the SDK must not add its own."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    captured = {}

    def fake_factory(**kwargs):
        captured.update(kwargs)
        return object()

    get_chat_model(make_config(api_key=None), model_factory=fake_factory)

    assert captured["max_retries"] == 0


def test_backstop_timeout_comes_from_config(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    captured = {}

    def fake_factory(**kwargs):
        captured.update(kwargs)
        return object()

    config = AIProviderConfig(
        openai_api_key=None,
        attempt_timeout_seconds=22,
    )

    get_chat_model(config, model_factory=fake_factory)

    assert captured["timeout"] == 22.0


def test_real_chat_openai_receives_no_retries_and_the_timeout(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    config = AIProviderConfig(
        openai_api_key="test-placeholder-secret",
        attempt_timeout_seconds=12,
    )

    model = get_chat_model(config)

    assert model.max_retries == 0
    assert model.request_timeout == 12.0
    assert model.root_client.max_retries == 0
    assert model.root_client.timeout == 12.0


def test_existing_factory_arguments_are_unchanged(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    captured = {}

    def fake_factory(**kwargs):
        captured.update(kwargs)
        return object()

    get_chat_model(make_config(api_key=None), model_factory=fake_factory)

    assert captured == {
        "model": "gpt-4.1-mini",
        "temperature": 0.0,
        "max_completion_tokens": 2000,
        "max_retries": 0,
        "timeout": 15.0,
    }
