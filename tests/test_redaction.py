import sys
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "src" / "responder_lambda"),
)

from evidence.redactor import redact_text


def test_redacts_aws_access_key():
    result = redact_text("key=AKIAIOSFODNN7EXAMPLE")
    assert "AKIAIOSFODNN7EXAMPLE" not in result
    assert "[REDACTED_AWS_KEY]" in result


def test_redacts_openai_key():
    secret = "sk-" + "a" * 30
    result = redact_text(f"api_key={secret}")

    assert secret not in result
    assert "[REDACTED_OPENAI_KEY]" in result


def test_redacts_github_token():
    secret = "ghp_" + "a" * 30
    result = redact_text(secret)

    assert secret not in result
    assert "[REDACTED_GITHUB_TOKEN]" in result


def test_redacts_slack_token():
    secret = "xoxb-" + "a" * 30
    result = redact_text(secret)

    assert secret not in result
    assert "[REDACTED_SLACK_TOKEN]" in result


def test_redacts_bearer_token():
    result = redact_text("Authorization: Bearer abc123secret")

    assert "abc123secret" not in result
    assert "[REDACTED]" in result


def test_redacts_password_assignment():
    result = redact_text("password=my-secret-password")

    assert "my-secret-password" not in result
    assert "[REDACTED]" in result


def test_preserves_normal_log_messages():
    message = "Database connection failed with timeout"

    assert redact_text(message) == message


def test_rejects_non_string_input():
    try:
        redact_text(123)
        assert False, "Expected TypeError"
    except TypeError:
        pass
