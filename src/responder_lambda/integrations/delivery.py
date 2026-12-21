import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.common.http import create_http_client
from responder_lambda.integrations.context import build_incident_context
from responder_lambda.integrations.idempotency import DeliveryStore
from responder_lambda.integrations.jira import JiraClient
from responder_lambda.integrations.secrets import (
    IntegrationSecrets,
    load_integration_secrets,
)
from responder_lambda.integrations.slack import SlackClient, build_slack_message

logger = logging.getLogger(__name__)

DESTINATIONS = ("slack", "jira")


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


def _lookup(store: DeliveryStore | None, incident_key: str, name: str) -> str | None:
    """Ask the store whether this destination already has the incident.

    A broken store must never block an alert, so a read failure means "not
    delivered yet". The worst case is a duplicate message, not a lost one.
    """

    if store is None:
        return None

    try:
        return store.get_delivery(incident_key, name)
    except Exception as error:  # noqa: BLE001
        logger.warning("Delivery store read failed: %s", type(error).__name__)
        return None


def _remember(
    store: DeliveryStore | None, incident_key: str, name: str, detail: str
) -> None:
    """Record a success. A failure here is logged but does not fail the message,
    because the incident really was delivered."""

    if store is None:
        return

    try:
        store.record_delivery(incident_key, name, detail)
    except Exception as error:  # noqa: BLE001
        logger.warning("Delivery store write failed: %s", type(error).__name__)


def _attempt(
    name: str,
    send: Callable[[], str],
    *,
    store: DeliveryStore | None,
    incident_key: str,
    previous: str | None,
) -> DestinationResult:
    if previous is not None:
        return DestinationResult(name, True, f"skipped:{previous}")

    # Deliberate failure boundary: one broken destination must not stop the
    # other, and only a fixed code is kept.
    try:
        detail = send()
    except Exception as error:  # noqa: BLE001
        return _failure(name, error)

    _remember(store, incident_key, name, detail)

    return DestinationResult(name, True, detail)


def deliver_incident(
    state: dict,
    event: dict,
    *,
    secret_id: str | None = None,
    secrets: IntegrationSecrets | None = None,
    secrets_client: Any = None,
    slack_client: SlackClient | None = None,
    jira_client: JiraClient | None = None,
    store: DeliveryStore | None = None,
) -> DeliveryResult | None:
    """Send the finished report to Slack and to Jira.

    Both destinations are always attempted. A failure in one does not skip the
    other. If any failed, DeliveryError is raised after both were tried.
    Events that were ignored (such as recovery notices) deliver nothing.

    With a store, destinations that already received this incident are skipped,
    so an SQS retry only repeats the part that failed.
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
    key = context.incident_key

    previous = {name: _lookup(store, key, name) for name in DESTINATIONS}
    pending = [name for name, found in previous.items() if found is None]

    http_client = None
    results: dict[str, DestinationResult] = {}

    try:
        if pending:
            needs_clients = (slack_client is None and "slack" in pending) or (
                jira_client is None and "jira" in pending
            )

            if needs_clients and secrets is None:
                try:
                    secrets = load_integration_secrets(
                        secret_id or "", client=secrets_client
                    )
                except IntegrationError as error:
                    raise DeliveryError(
                        DeliveryResult((_failure("secrets", error),))
                    ) from None

            if needs_clients:
                http_client = create_http_client()

        def send_slack() -> str:
            client = slack_client or SlackClient(
                secrets.slack_webhook_url, http_client=http_client
            )
            client.post(build_slack_message(report, context))
            return "sent"

        def send_jira() -> str:
            client = jira_client or JiraClient(
                base_url=secrets.jira_base_url,
                email=secrets.jira_email,
                api_token=secrets.jira_api_token,
                project_key=secrets.jira_project_key,
                http_client=http_client,
            )
            outcome = client.create_incident_issue(report, context)
            word = "created" if outcome.created else "existing"
            return f"{word}:{outcome.issue_key}"

        senders = {"slack": send_slack, "jira": send_jira}

        for name in DESTINATIONS:
            results[name] = _attempt(
                name,
                senders[name],
                store=store,
                incident_key=key,
                previous=previous[name],
            )
    finally:
        if http_client is not None:
            http_client.close()

    result = DeliveryResult(tuple(results[name] for name in DESTINATIONS))

    logger.info("Delivery result: %s", result.summary())

    if not result.ok:
        raise DeliveryError(result)

    return result
