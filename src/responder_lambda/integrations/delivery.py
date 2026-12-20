import logging
from dataclasses import dataclass
from typing import Any

from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.common.http import create_http_client
from responder_lambda.integrations.context import build_incident_context
from responder_lambda.integrations.jira import JiraClient
from responder_lambda.integrations.secrets import (
    IntegrationSecrets,
    load_integration_secrets,
)
from responder_lambda.integrations.slack import SlackClient, build_slack_message

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DestinationResult:
    name: str
    ok: bool
    detail: (
        str  # a fixed word or code such as "sent", "created:INC-1", "SLACK_HTTP_404"
    )


@dataclass(frozen=True)
class DeliveryResult:
    destinations: tuple[DestinationResult, ...]

    @property
    def ok(self) -> bool:
        return all(destination.ok for destination in self.destinations)

    def summary(self) -> str:
        return " ".join(f"{d.name}={d.detail}" for d in self.destinations)


class DeliveryError(Exception):
    """At least one destination failed. The message holds fixed codes only.

    Raising it makes the Lambda fail the SQS message, so SQS retries it and the
    dead-letter queue keeps the original incident if the retries run out.
    """

    def __init__(self, result: DeliveryResult) -> None:
        super().__init__(f"DELIVERY_FAILED {result.summary()}")
        self.result = result


def _failure(name: str, error: BaseException) -> DestinationResult:
    code = (
        error.code
        if isinstance(error, IntegrationError)
        else (f"UNEXPECTED:{type(error).__name__}")
    )

    return DestinationResult(name, False, code)


def deliver_incident(
    state: dict,
    event: dict,
    *,
    secret_id: str | None = None,
    secrets: IntegrationSecrets | None = None,
    secrets_client: Any = None,
    slack_client: SlackClient | None = None,
    jira_client: JiraClient | None = None,
) -> DeliveryResult | None:
    """Send the finished report to Slack and to Jira.

    Both destinations are always attempted. A failure in one does not skip the
    other. If any failed, DeliveryError is raised after both were tried.
    Events that were ignored (such as recovery notices) deliver nothing.
    """

    bundle = state.get("evidence_bundle")

    if isinstance(bundle, dict) and bundle.get("ignored"):
        return None

    report = state.get("incident_report")

    if report is None:
        raise DeliveryError(
            DeliveryResult((DestinationResult("report", False, "NO_REPORT"),))
        )

    context = build_incident_context(state, event)

    if secrets is None and (slack_client is None or jira_client is None):
        try:
            secrets = load_integration_secrets(secret_id or "", client=secrets_client)
        except IntegrationError as error:
            raise DeliveryError(DeliveryResult((_failure("secrets", error),))) from None

    http_client = None
    results = []

    try:
        if slack_client is None or jira_client is None:
            http_client = create_http_client()

        try:
            client = slack_client or SlackClient(
                secrets.slack_webhook_url, http_client=http_client
            )
            client.post(build_slack_message(report, context))
            results.append(DestinationResult("slack", True, "sent"))
        # Deliberate failure boundary: one broken destination must not stop the
        # other, and only a fixed code is kept.
        except Exception as error:  # noqa: BLE001
            results.append(_failure("slack", error))

        try:
            client = jira_client or JiraClient(
                base_url=secrets.jira_base_url,
                email=secrets.jira_email,
                api_token=secrets.jira_api_token,
                project_key=secrets.jira_project_key,
                http_client=http_client,
            )
            outcome = client.create_incident_issue(report, context)
            state_word = "created" if outcome.created else "existing"
            results.append(
                DestinationResult("jira", True, f"{state_word}:{outcome.issue_key}")
            )
        except Exception as error:  # noqa: BLE001
            results.append(_failure("jira", error))
    finally:
        if http_client is not None:
            http_client.close()

    result = DeliveryResult(tuple(results))

    logger.info("Delivery result: %s", result.summary())

    if not result.ok:
        raise DeliveryError(result)

    return result
