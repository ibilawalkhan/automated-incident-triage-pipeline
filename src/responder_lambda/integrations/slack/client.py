import httpx
from pydantic import SecretStr

from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.common.http import (
    create_http_client,
    https_parts,
    quiet_http_logging,
    send_request,
)

SLACK_WEBHOOK_HOST = "hooks.slack.com"

# Error words Slack documents. Only these are copied into our failure codes.
KNOWN_SLACK_ERRORS = frozenset(
    {
        "invalid_payload",
        "no_text",
        "invalid_token",
        "no_service",
        "no_active_hooks",
        "no_team",
        "team_disabled",
        "action_prohibited",
        "channel_is_archived",
        "channel_not_found",
        "user_not_found",
        "posting_to_general_channel_denied",
        "too_many_attachments",
    }
)


class SlackClient:
    """Posts a message to a Slack incoming webhook over HTTPS."""

    def __init__(
        self,
        webhook_url: SecretStr,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        parts = https_parts(webhook_url.get_secret_value())

        if parts is None or parts.hostname != SLACK_WEBHOOK_HOST:
            raise IntegrationError("SLACK_INVALID_WEBHOOK")

        self._webhook_url = webhook_url
        quiet_http_logging()
        self._http = http_client or create_http_client()

    def post(self, message: dict) -> None:
        """Send the message. Raises IntegrationError with a fixed code on failure."""

        response = send_request(
            self._http,
            "POST",
            self._webhook_url.get_secret_value(),
            prefix="SLACK",
            json=message,
        )

        body = response.text.strip()

        if response.status_code != 200:
            code = f"SLACK_HTTP_{response.status_code}"

            if body in KNOWN_SLACK_ERRORS:
                code += f":{body}"

            raise IntegrationError(code)

        if body != "ok":
            raise IntegrationError("SLACK_UNEXPECTED_RESPONSE")
