import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any

import boto3
from pydantic import BaseModel, ConfigDict, SecretStr

from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.common.http import https_parts

logger = logging.getLogger(__name__)

REGION = "ap-southeast-2"
CACHE_SECONDS = 300.0

SLACK_WEBHOOK_HOST = "hooks.slack.com"

_PROJECT_KEY = re.compile(r"^[A-Z][A-Z0-9_]{1,9}$")

REQUIRED_KEYS = (
    "slack_webhook_url",
    "jira_base_url",
    "jira_email",
    "jira_api_token",
    "jira_project_key",
)


class IntegrationSecrets(BaseModel):
    """Credentials for Slack and Jira. Secret values are hidden in repr and str."""

    model_config = ConfigDict(frozen=True)

    slack_webhook_url: SecretStr
    jira_base_url: str
    jira_email: str
    jira_api_token: SecretStr
    jira_project_key: str


_cache: dict[str, tuple[float, IntegrationSecrets]] = {}


def clear_secret_cache() -> None:
    _cache.clear()


def _https_parts(value: object, field: str):
    parts = https_parts(value)

    if parts is None:
        raise IntegrationError(f"SECRET_INVALID_VALUE:{field}")

    return parts


def parse_integration_secrets(raw: str) -> IntegrationSecrets:
    """Validate the secret's JSON. Errors name the field, never the value."""

    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise IntegrationError("SECRET_INVALID_JSON") from None

    if not isinstance(data, dict):
        raise IntegrationError("SECRET_INVALID_JSON")

    missing = [key for key in REQUIRED_KEYS if not data.get(key)]

    if missing:
        raise IntegrationError("SECRET_MISSING_KEYS:" + ",".join(missing))

    for key in REQUIRED_KEYS:
        if not isinstance(data[key], str):
            raise IntegrationError(f"SECRET_INVALID_VALUE:{key}")

    webhook = _https_parts(data["slack_webhook_url"], "slack_webhook_url")

    if webhook.hostname != SLACK_WEBHOOK_HOST:
        raise IntegrationError("SECRET_INVALID_VALUE:slack_webhook_url")

    jira = _https_parts(data["jira_base_url"], "jira_base_url")

    if not _PROJECT_KEY.fullmatch(data["jira_project_key"]):
        raise IntegrationError("SECRET_INVALID_VALUE:jira_project_key")

    return IntegrationSecrets(
        slack_webhook_url=SecretStr(data["slack_webhook_url"]),
        jira_base_url=f"https://{jira.netloc}",
        jira_email=data["jira_email"],
        jira_api_token=SecretStr(data["jira_api_token"]),
        jira_project_key=data["jira_project_key"],
    )


def load_integration_secrets(
    secret_id: str,
    *,
    client: Any = None,
    clock: Callable[[], float] = time.monotonic,
) -> IntegrationSecrets:
    """Read the integration credentials from AWS Secrets Manager.

    The result is cached for a few minutes inside a warm Lambda container.
    Failures give a fixed code and never include the secret or the AWS message.
    """

    if not isinstance(secret_id, str) or not secret_id:
        raise IntegrationError("SECRET_ID_MISSING")

    cached = _cache.get(secret_id)

    if cached and clock() - cached[0] < CACHE_SECONDS:
        return cached[1]

    secrets_client = client or boto3.client("secretsmanager", region_name=REGION)

    try:
        response = secrets_client.get_secret_value(SecretId=secret_id)
    # Deliberate failure boundary: AWS error text can include the secret's name
    # and account details, so only the exception type is kept.
    except Exception as error:  # noqa: BLE001
        raise IntegrationError(f"SECRET_UNAVAILABLE:{type(error).__name__}") from None

    secret_string = response.get("SecretString") if isinstance(response, dict) else None

    if not isinstance(secret_string, str):
        raise IntegrationError("SECRET_INVALID_JSON")

    secrets = parse_integration_secrets(secret_string)

    _cache[secret_id] = (clock(), secrets)
    logger.info("Integration credentials loaded.")

    return secrets
