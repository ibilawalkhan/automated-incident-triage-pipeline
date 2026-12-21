import logging

import pytest
from pydantic import SecretStr

from responder_lambda import aws_secrets
from responder_lambda.ai import graph as graph_module
from responder_lambda.ai import openai_key
from responder_lambda.ai.openai_key import (
    CACHE_SECONDS,
    clear_openai_key_cache,
    with_openai_api_key,
)
from responder_lambda.config import AIProviderConfig

SECRET_ID = "incident-triage/openai-api-key"
KEY = "placeholder-openai-key"


class FakeClient:
    def __init__(self, value=KEY, error=None):
        self.value = value
        self.error = error
        self.requests = []

    def get_secret_value(self, **kwargs):
        self.requests.append(kwargs)

        if self.error:
            raise self.error

        return {"SecretString": self.value}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    clear_openai_key_cache()
    yield
    clear_openai_key_cache()


def config_with_secret(monkeypatch, secret_id=SECRET_ID):
    monkeypatch.setenv("OPENAI_SECRET_ID", secret_id)
    return AIProviderConfig()


def key_of(config):
    return config.openai_api_key.get_secret_value() if config.openai_api_key else None


def test_the_secret_name_comes_from_the_environment(monkeypatch):
    assert config_with_secret(monkeypatch).openai_secret_id == SECRET_ID


def test_no_secret_name_is_configured_by_default():
    assert AIProviderConfig().openai_secret_id is None


def test_the_key_is_loaded_from_the_named_secret(monkeypatch):
    client = FakeClient()

    result = with_openai_api_key(config_with_secret(monkeypatch), client=client)

    assert key_of(result) == KEY
    assert client.requests == [{"SecretId": SECRET_ID}]


def test_surrounding_whitespace_is_removed(monkeypatch):
    client = FakeClient(value=f"  {KEY}\n")

    result = with_openai_api_key(config_with_secret(monkeypatch), client=client)

    assert key_of(result) == KEY


def test_the_rest_of_the_config_is_unchanged(monkeypatch):
    monkeypatch.setenv("AI_MODEL", "another-model")
    config = config_with_secret(monkeypatch)

    result = with_openai_api_key(config, client=FakeClient())

    assert result.model == "another-model"
    assert config.openai_api_key is None


def test_an_environment_key_wins_and_aws_is_not_called(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "from-environment")
    client = FakeClient()

    result = with_openai_api_key(config_with_secret(monkeypatch), client=client)

    assert key_of(result) == "from-environment"
    assert client.requests == []


def test_an_empty_environment_key_does_not_block_the_secret(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")

    result = with_openai_api_key(config_with_secret(monkeypatch), client=FakeClient())

    assert key_of(result) == KEY


def test_without_a_secret_name_nothing_is_read():
    client = FakeClient()

    result = with_openai_api_key(AIProviderConfig(), client=client)

    assert result.openai_api_key is None
    assert client.requests == []


def test_another_provider_never_reads_the_openai_secret(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "bedrock")
    client = FakeClient()

    with_openai_api_key(config_with_secret(monkeypatch), client=client)

    assert client.requests == []


@pytest.mark.parametrize("value", ["", "   ", '{"api_key": "x"}', '["x"]'])
def test_a_value_that_is_not_a_plain_key_is_refused(monkeypatch, caplog, value):
    client = FakeClient(value=value)

    with caplog.at_level(logging.WARNING):
        result = with_openai_api_key(config_with_secret(monkeypatch), client=client)

    assert result.openai_api_key is None
    assert "SECRET_NOT_A_PLAIN_KEY" in caplog.text
    assert "api_key" not in caplog.text


def test_a_read_failure_leaves_the_config_unconfigured_and_logs_a_code_only(
    monkeypatch, caplog
):
    client = FakeClient(error=RuntimeError("arn:aws:secretsmanager:detail"))

    with caplog.at_level(logging.WARNING):
        result = with_openai_api_key(config_with_secret(monkeypatch), client=client)

    assert result.openai_api_key is None
    assert "SECRET_UNAVAILABLE:RuntimeError" in caplog.text
    assert "arn:" not in caplog.text


def test_the_key_is_never_logged_or_shown(monkeypatch, caplog):
    with caplog.at_level(logging.DEBUG):
        result = with_openai_api_key(
            config_with_secret(monkeypatch), client=FakeClient()
        )

    assert KEY not in caplog.text
    assert KEY not in repr(result)
    assert isinstance(result.openai_api_key, SecretStr)


def test_the_key_is_cached_and_then_expires(monkeypatch):
    config = config_with_secret(monkeypatch)
    client = FakeClient()
    now = [1000.0]

    def clock():
        return now[0]

    with_openai_api_key(config, client=client, clock=clock)
    now[0] += CACHE_SECONDS - 1
    with_openai_api_key(config, client=client, clock=clock)
    assert len(client.requests) == 1

    now[0] += 2
    with_openai_api_key(config, client=client, clock=clock)
    assert len(client.requests) == 2
    assert CACHE_SECONDS == 300


def test_failures_are_not_cached(monkeypatch):
    config = config_with_secret(monkeypatch)

    with_openai_api_key(config, client=FakeClient(error=RuntimeError("down")))
    result = with_openai_api_key(config, client=FakeClient())

    assert key_of(result) == KEY


def test_different_secret_names_are_cached_separately(monkeypatch):
    with_openai_api_key(config_with_secret(monkeypatch, "one"), client=FakeClient("a"))
    result = with_openai_api_key(
        config_with_secret(monkeypatch, "two"), client=FakeClient("b")
    )

    assert key_of(result) == "b"


# --- wiring into the workflow -------------------------------------------------------


def run_analyze(monkeypatch, client):
    created = []

    def fake_get_chat_model(config):
        created.append(config)
        raise graph_module.ProviderConfigurationError("stop before any model call")

    monkeypatch.setattr(graph_module, "get_chat_model", fake_get_chat_model)
    monkeypatch.setattr(aws_secrets.boto3, "client", lambda *a, **k: client)

    analyze = graph_module.build_graph().nodes["analyze"]
    result = analyze.invoke({"event": {}, "evidence_bundle": {}})

    return created, result


def test_the_workflow_builds_the_model_with_the_key_from_the_secret(monkeypatch):
    monkeypatch.setenv("OPENAI_SECRET_ID", SECRET_ID)

    created, _ = run_analyze(monkeypatch, FakeClient())

    assert key_of(created[0]) == KEY


def test_an_unreadable_secret_becomes_a_not_configured_failure(monkeypatch):
    monkeypatch.setenv("OPENAI_SECRET_ID", SECRET_ID)
    client = FakeClient(error=RuntimeError("denied"))
    monkeypatch.setattr(aws_secrets.boto3, "client", lambda *a, **k: client)

    analyze = graph_module.build_graph().nodes["analyze"]
    result = analyze.invoke({"event": {}, "evidence_bundle": {}})

    assert result["error"] == "ANALYSIS_FAILED:NOT_CONFIGURED"
    assert result["incident_report"] is None


def test_an_injected_model_never_reads_the_secret(monkeypatch):
    monkeypatch.setenv("OPENAI_SECRET_ID", SECRET_ID)

    def forbidden(config, **kwargs):
        raise AssertionError("secret must not be read")

    monkeypatch.setattr(graph_module, "with_openai_api_key", forbidden)

    analyze = graph_module.build_graph(model=object()).nodes["analyze"]
    analyze.invoke({"event": {}, "evidence_bundle": {}})

    assert openai_key._cache == {}
