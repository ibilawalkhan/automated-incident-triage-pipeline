import json
import logging

import pytest

from responder_lambda.integrations import secrets as secrets_module
from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.secrets import (
    CACHE_SECONDS,
    REQUIRED_KEYS,
    clear_secret_cache,
    load_integration_secrets,
    parse_integration_secrets,
)

WEBHOOK = "https://hooks.slack.com/services/TPLACEHOLDER/BPLACEHOLDER/placeholder"
TOKEN = "placeholder-jira-token"


def valid_secret(**overrides):
    data = {
        "slack_webhook_url": WEBHOOK,
        "jira_base_url": "https://example-site.atlassian.net/",
        "jira_email": "alerts@example.com",
        "jira_api_token": TOKEN,
        "jira_project_key": "INC",
    }
    data.update(overrides)
    return data


class FakeSecretsClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.requests = []

    def get_secret_value(self, **kwargs):
        self.requests.append(kwargs)

        if self.error:
            raise self.error

        return self.response


def client_returning(data):
    return FakeSecretsClient({"SecretString": json.dumps(data)})


@pytest.fixture(autouse=True)
def fresh_cache():
    clear_secret_cache()
    yield
    clear_secret_cache()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# --- parsing ----------------------------------------------------------------------


def test_a_valid_secret_is_parsed():
    secrets = parse_integration_secrets(json.dumps(valid_secret()))

    assert secrets.slack_webhook_url.get_secret_value() == WEBHOOK
    assert secrets.jira_api_token.get_secret_value() == TOKEN
    assert secrets.jira_email == "alerts@example.com"
    assert secrets.jira_project_key == "INC"


def test_the_jira_url_is_normalised_without_a_trailing_slash_or_path():
    secrets = parse_integration_secrets(
        json.dumps(
            valid_secret(jira_base_url="https://example-site.atlassian.net/wiki/x")
        )
    )

    assert secrets.jira_base_url == "https://example-site.atlassian.net"


def test_secret_values_are_hidden_from_repr_and_str():
    secrets = parse_integration_secrets(json.dumps(valid_secret()))

    for text in (repr(secrets), str(secrets)):
        assert WEBHOOK not in text
        assert TOKEN not in text
        assert "TPLACEHOLDER" not in text


@pytest.mark.parametrize("key", REQUIRED_KEYS)
def test_each_required_key_is_enforced(key):
    data = valid_secret()
    del data[key]

    with pytest.raises(IntegrationError) as error:
        parse_integration_secrets(json.dumps(data))

    assert error.value.code == f"SECRET_MISSING_KEYS:{key}"


def test_empty_values_count_as_missing():
    with pytest.raises(IntegrationError, match="SECRET_MISSING_KEYS:jira_email"):
        parse_integration_secrets(json.dumps(valid_secret(jira_email="")))


def test_all_missing_keys_are_listed():
    with pytest.raises(IntegrationError) as error:
        parse_integration_secrets("{}")

    assert error.value.code == "SECRET_MISSING_KEYS:" + ",".join(REQUIRED_KEYS)


@pytest.mark.parametrize("raw", ["not json", "", "[]", "5", "null", None])
def test_invalid_json_is_rejected(raw):
    with pytest.raises(IntegrationError) as error:
        parse_integration_secrets(raw)

    assert error.value.code == "SECRET_INVALID_JSON"


@pytest.mark.parametrize(
    "field, value",
    [
        ("slack_webhook_url", "http://hooks.slack.com/services/x"),
        ("slack_webhook_url", "https://evil.example/services/x"),
        ("slack_webhook_url", "https://hooks.slack.com.evil.example/x"),
        ("slack_webhook_url", "https://user:pass@hooks.slack.com/x"),
        ("slack_webhook_url", "hooks.slack.com/services/x"),
        ("jira_base_url", "http://example-site.atlassian.net"),
        ("jira_base_url", "https://user:pass@example-site.atlassian.net"),
        ("jira_base_url", "example-site.atlassian.net"),
        ("jira_project_key", "inc"),
        ("jira_project_key", "I"),
        ("jira_project_key", "INC OR 1=1"),
        ("jira_project_key", '"INC"'),
        ("jira_project_key", "TOOLONGKEY123"),
        ("jira_api_token", 12345),
        ("jira_email", ["a"]),
    ],
)
def test_unsafe_values_are_rejected_by_field_name_only(field, value):
    with pytest.raises(IntegrationError) as error:
        parse_integration_secrets(json.dumps(valid_secret(**{field: value})))

    assert error.value.code == f"SECRET_INVALID_VALUE:{field}"
    if len(str(value)) > 5:
        assert str(value) not in error.value.code


# --- loading ----------------------------------------------------------------------


def test_loading_reads_the_named_secret():
    client = client_returning(valid_secret())

    secrets = load_integration_secrets("incident-copilot/integrations", client=client)

    assert client.requests == [{"SecretId": "incident-copilot/integrations"}]
    assert secrets.jira_project_key == "INC"


def test_the_default_client_uses_the_agreed_region(monkeypatch):
    created = {}

    def fake_client(service, **kwargs):
        created.update(service=service, **kwargs)
        return client_returning(valid_secret())

    monkeypatch.setattr(secrets_module.boto3, "client", fake_client)

    load_integration_secrets("id")

    assert created == {"service": "secretsmanager", "region_name": "ap-southeast-2"}


@pytest.mark.parametrize("secret_id", ["", None, 5])
def test_a_missing_secret_id_is_rejected(secret_id):
    with pytest.raises(IntegrationError, match="SECRET_ID_MISSING"):
        load_integration_secrets(secret_id, client=client_returning(valid_secret()))


def test_aws_errors_become_a_fixed_code_without_the_aws_message():
    class AccessDenied(Exception):
        pass

    client = FakeSecretsClient(
        error=AccessDenied("not allowed on arn:aws:secretsmanager:secret-name")
    )

    with pytest.raises(IntegrationError) as error:
        load_integration_secrets("id", client=client)

    assert error.value.code == "SECRET_UNAVAILABLE:AccessDenied"
    assert "arn" not in str(error.value)
    assert error.value.__suppress_context__ is True


def test_a_binary_only_secret_is_rejected():
    client = FakeSecretsClient({"SecretBinary": b"abc"})

    with pytest.raises(IntegrationError, match="SECRET_INVALID_JSON"):
        load_integration_secrets("id", client=client)


def test_a_malformed_response_is_rejected():
    with pytest.raises(IntegrationError, match="SECRET_INVALID_JSON"):
        load_integration_secrets("id", client=FakeSecretsClient("not a dict"))


# --- caching ----------------------------------------------------------------------


def test_the_cache_lifetime_is_five_minutes():
    assert CACHE_SECONDS == 300


def test_the_secret_is_cached_between_calls():
    client = client_returning(valid_secret())
    clock = Clock()

    first = load_integration_secrets("id", client=client, clock=clock)
    second = load_integration_secrets("id", client=client, clock=clock)

    assert first is second
    assert len(client.requests) == 1


def test_the_cache_expires():
    client = client_returning(valid_secret())
    clock = Clock()

    load_integration_secrets("id", client=client, clock=clock)
    clock.now += CACHE_SECONDS - 1
    load_integration_secrets("id", client=client, clock=clock)
    clock.now += 2
    load_integration_secrets("id", client=client, clock=clock)

    assert len(client.requests) == 2


def test_different_secret_ids_are_cached_separately():
    client = client_returning(valid_secret())

    load_integration_secrets("one", client=client)
    load_integration_secrets("two", client=client)

    assert len(client.requests) == 2


def test_failures_are_not_cached():
    failing = FakeSecretsClient(error=RuntimeError("down"))

    with pytest.raises(IntegrationError):
        load_integration_secrets("id", client=failing)

    working = client_returning(valid_secret())

    assert load_integration_secrets("id", client=working).jira_project_key == "INC"


def test_the_cache_can_be_cleared():
    client = client_returning(valid_secret())

    load_integration_secrets("id", client=client)
    clear_secret_cache()
    load_integration_secrets("id", client=client)

    assert len(client.requests) == 2


# --- logging ----------------------------------------------------------------------


def test_nothing_secret_is_logged(caplog):
    client = client_returning(valid_secret())

    with caplog.at_level(logging.DEBUG):
        load_integration_secrets("id", client=client)

    assert WEBHOOK not in caplog.text
    assert TOKEN not in caplog.text
    assert "TPLACEHOLDER" not in caplog.text


def test_a_json_syntax_error_does_not_leak_through_the_chain():
    with pytest.raises(IntegrationError) as error:
        parse_integration_secrets("{not json")

    assert error.value.__suppress_context__ is True
