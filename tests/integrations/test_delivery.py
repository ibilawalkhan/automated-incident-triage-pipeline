import json
import logging

import httpx
import pytest
from pydantic import SecretStr

from responder_lambda.ai.schemas import IncidentReport
from responder_lambda.integrations import delivery as delivery_module
from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.delivery import (
    DeliveryError,
    DeliveryResult,
    DestinationResult,
    deliver_incident,
)
from responder_lambda.integrations.jira import JiraResult
from responder_lambda.integrations.secrets import (
    IntegrationSecrets,
    clear_secret_cache,
)

EVENT = {
    "source": "aws.cloudwatch",
    "detail-type": "CloudWatch Alarm State Change",
    "region": "ap-southeast-2",
    "time": "2026-11-11T06:49:36Z",
    "detail": {
        "alarmName": "orders-api-error-alarm",
        "state": {"value": "ALARM"},
    },
}

WEBHOOK = "https://hooks.slack.com/services/TPLACEHOLDER/BPLACEHOLDER/placeholder"
TOKEN = "placeholder-jira-token"
SECRET = "hunter2"


def make_secrets():
    return IntegrationSecrets(
        slack_webhook_url=SecretStr(WEBHOOK),
        jira_base_url="https://example-site.atlassian.net",
        jira_email="alerts@example.com",
        jira_api_token=SecretStr(TOKEN),
        jira_project_key="INC",
    )


def make_state(**overrides):
    state = {
        "event": EVENT,
        "evidence_bundle": {"ignored": False},
        "incident_report": IncidentReport(
            severity="P3",
            summary="A test incident.",
            hypotheses=[],
            next_steps=[],
            evidence_limited=True,
        ),
        "analysis_mode": "ai",
        "error": None,
    }
    state.update(overrides)
    return state


class FakeSlack:
    def __init__(self, error=None):
        self.error = error
        self.messages = []

    def post(self, message):
        self.messages.append(message)

        if self.error:
            raise self.error


class FakeJira:
    def __init__(self, error=None, created=True, key="INC-1"):
        self.error = error
        self.created = created
        self.key = key
        self.calls = []

    def create_incident_issue(self, report, context):
        self.calls.append((report, context))

        if self.error:
            raise self.error

        return JiraResult(self.key, self.created)


@pytest.fixture(autouse=True)
def fresh_cache():
    clear_secret_cache()
    yield
    clear_secret_cache()


# --- success ----------------------------------------------------------------------


def test_both_destinations_receive_the_report():
    slack, jira = FakeSlack(), FakeJira()

    result = deliver_incident(
        make_state(),
        EVENT,
        secrets=make_secrets(),
        slack_client=slack,
        jira_client=jira,
    )

    assert result.ok
    assert len(slack.messages) == 1
    assert len(jira.calls) == 1
    assert result.summary() == "slack=sent jira=created:INC-1"


def test_an_existing_ticket_is_reported_as_existing():
    result = deliver_incident(
        make_state(),
        EVENT,
        secrets=make_secrets(),
        slack_client=FakeSlack(),
        jira_client=FakeJira(created=False, key="INC-8"),
    )

    assert result.summary() == "slack=sent jira=existing:INC-8"


def test_the_same_context_goes_to_both_destinations():
    slack, jira = FakeSlack(), FakeJira()

    deliver_incident(
        make_state(),
        EVENT,
        secrets=make_secrets(),
        slack_client=slack,
        jira_client=jira,
    )

    _, context = jira.calls[0]

    assert context.alarm_name == "orders-api-error-alarm"
    assert context.incident_key in json.dumps(slack.messages[0])


# --- failures ---------------------------------------------------------------------


def test_a_slack_failure_still_creates_the_ticket_then_raises():
    slack = FakeSlack(error=IntegrationError("SLACK_HTTP_404"))
    jira = FakeJira()

    with pytest.raises(DeliveryError) as error:
        deliver_incident(
            make_state(),
            EVENT,
            secrets=make_secrets(),
            slack_client=slack,
            jira_client=jira,
        )

    assert len(jira.calls) == 1
    assert error.value.result.summary() == "slack=SLACK_HTTP_404 jira=created:INC-1"
    assert str(error.value) == (
        "DELIVERY_FAILED slack=SLACK_HTTP_404 jira=created:INC-1"
    )


def test_a_jira_failure_still_posts_to_slack_then_raises():
    slack = FakeSlack()
    jira = FakeJira(error=IntegrationError("JIRA_HTTP_401"))

    with pytest.raises(DeliveryError) as error:
        deliver_incident(
            make_state(),
            EVENT,
            secrets=make_secrets(),
            slack_client=slack,
            jira_client=jira,
        )

    assert len(slack.messages) == 1
    assert error.value.result.summary() == "slack=sent jira=JIRA_HTTP_401"


def test_both_failing_reports_both_codes():
    with pytest.raises(DeliveryError) as error:
        deliver_incident(
            make_state(),
            EVENT,
            secrets=make_secrets(),
            slack_client=FakeSlack(error=IntegrationError("SLACK_TIMEOUT")),
            jira_client=FakeJira(error=IntegrationError("JIRA_TIMEOUT")),
        )

    assert error.value.result.summary() == "slack=SLACK_TIMEOUT jira=JIRA_TIMEOUT"
    assert not error.value.result.ok


def test_an_unexpected_error_is_kept_as_its_type_only():
    slack = FakeSlack(error=RuntimeError(f"boom {SECRET} {WEBHOOK}"))

    with pytest.raises(DeliveryError) as error:
        deliver_incident(
            make_state(),
            EVENT,
            secrets=make_secrets(),
            slack_client=slack,
            jira_client=FakeJira(),
        )

    assert error.value.result.destinations[0].detail == "UNEXPECTED:RuntimeError"
    assert SECRET not in str(error.value)
    assert "hooks.slack.com" not in str(error.value)


def test_the_error_chain_does_not_hold_the_original_exception():
    slack = FakeSlack(error=RuntimeError(f"boom {SECRET}"))

    with pytest.raises(DeliveryError) as error:
        deliver_incident(
            make_state(),
            EVENT,
            secrets=make_secrets(),
            slack_client=slack,
            jira_client=FakeJira(),
        )

    assert error.value.__cause__ is None


def test_a_secret_failure_hides_the_underlying_exception(monkeypatch):
    def failing(secret_id, client=None):
        raise IntegrationError("SECRET_UNAVAILABLE:AccessDenied")

    monkeypatch.setattr(delivery_module, "load_integration_secrets", failing)

    with pytest.raises(DeliveryError) as error:
        deliver_incident(make_state(), EVENT, secret_id="x")

    assert error.value.__suppress_context__ is True


def test_the_outcome_is_logged_with_codes_only(caplog):
    with caplog.at_level(logging.INFO):
        deliver_incident(
            make_state(),
            EVENT,
            secrets=make_secrets(),
            slack_client=FakeSlack(),
            jira_client=FakeJira(),
        )

    assert "Delivery result: slack=sent jira=created:INC-1" in caplog.text


def test_a_missing_report_is_a_delivery_failure():
    with pytest.raises(DeliveryError) as error:
        deliver_incident(
            make_state(incident_report=None),
            EVENT,
            secrets=make_secrets(),
            slack_client=FakeSlack(),
            jira_client=FakeJira(),
        )

    assert error.value.result.summary() == "report=NO_REPORT"


def test_an_event_without_the_fields_for_a_key_raises_before_sending():
    slack = FakeSlack()
    broken_event = {"detail": {"alarmName": "x"}}

    with pytest.raises(ValueError, match="incident key"):
        deliver_incident(
            make_state(),
            broken_event,
            secrets=make_secrets(),
            slack_client=slack,
            jira_client=FakeJira(),
        )

    assert slack.messages == []


# --- ignored events ---------------------------------------------------------------


def test_ignored_events_deliver_nothing():
    slack, jira = FakeSlack(), FakeJira()

    result = deliver_incident(
        make_state(evidence_bundle={"ignored": True}, incident_report=None),
        EVENT,
        secrets=make_secrets(),
        slack_client=slack,
        jira_client=jira,
    )

    assert result is None
    assert slack.messages == []
    assert jira.calls == []


# --- secrets ----------------------------------------------------------------------


def test_secrets_are_loaded_from_secrets_manager_when_not_supplied(monkeypatch):
    requested = []

    def fake_load(secret_id, client=None):
        requested.append(secret_id)
        return make_secrets()

    def handler(request):
        if request.url.host == "hooks.slack.com":
            return httpx.Response(200, text="ok")

        return (
            httpx.Response(200, json={"issues": []})
            if request.method == "GET"
            else httpx.Response(201, json={"key": "INC-1"})
        )

    monkeypatch.setattr(delivery_module, "load_integration_secrets", fake_load)
    monkeypatch.setattr(
        delivery_module,
        "create_http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )

    deliver_incident(make_state(), EVENT, secret_id="incident-copilot/integrations")

    assert requested == ["incident-copilot/integrations"]


def test_secrets_are_not_loaded_when_both_clients_are_supplied(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("secrets must not be loaded")

    monkeypatch.setattr(delivery_module, "load_integration_secrets", forbidden)

    deliver_incident(
        make_state(), EVENT, slack_client=FakeSlack(), jira_client=FakeJira()
    )


def test_a_secret_loading_failure_is_a_delivery_failure_and_nothing_is_sent(
    monkeypatch,
):
    def failing(secret_id, client=None):
        raise IntegrationError("SECRET_UNAVAILABLE:AccessDenied")

    monkeypatch.setattr(delivery_module, "load_integration_secrets", failing)
    slack = FakeSlack()

    with pytest.raises(DeliveryError) as error:
        deliver_incident(make_state(), EVENT, secret_id="x", slack_client=slack)

    assert error.value.result.summary() == "secrets=SECRET_UNAVAILABLE:AccessDenied"
    assert slack.messages == []


def test_a_missing_secret_id_is_reported_not_crashed():
    with pytest.raises(DeliveryError) as error:
        deliver_incident(make_state(), EVENT)

    assert error.value.result.summary() == "secrets=SECRET_ID_MISSING"


# --- end to end with mocked HTTP --------------------------------------------------


def test_real_clients_deliver_through_mocked_http(monkeypatch):
    requests_seen = []

    def handler(request):
        requests_seen.append((request.method, request.url.host, request.url.path))

        if request.url.host == "hooks.slack.com":
            return httpx.Response(200, text="ok")

        if request.method == "GET":
            return httpx.Response(200, json={"issues": []})

        return httpx.Response(201, json={"key": "INC-11"})

    monkeypatch.setattr(
        delivery_module,
        "create_http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )

    result = deliver_incident(make_state(), EVENT, secrets=make_secrets())

    assert result.summary() == "slack=sent jira=created:INC-11"
    assert requests_seen == [
        ("POST", "hooks.slack.com", WEBHOOK.replace("https://hooks.slack.com", "")),
        ("GET", "example-site.atlassian.net", "/rest/api/3/search/jql"),
        ("POST", "example-site.atlassian.net", "/rest/api/3/issue"),
    ]


def test_the_shared_http_client_is_closed_afterwards(monkeypatch):
    closed = []

    class TrackedClient(httpx.Client):
        def close(self):
            closed.append(True)
            super().close()

    def handler(request):
        if request.url.host == "hooks.slack.com":
            return httpx.Response(200, text="ok")

        return (
            httpx.Response(200, json={"issues": []})
            if request.method == "GET"
            else httpx.Response(201, json={"key": "INC-1"})
        )

    monkeypatch.setattr(
        delivery_module,
        "create_http_client",
        lambda: TrackedClient(transport=httpx.MockTransport(handler)),
    )

    deliver_incident(make_state(), EVENT, secrets=make_secrets())

    assert closed == [True]


def test_the_client_is_closed_even_when_delivery_fails(monkeypatch):
    closed = []

    class TrackedClient(httpx.Client):
        def close(self):
            closed.append(True)
            super().close()

    monkeypatch.setattr(
        delivery_module,
        "create_http_client",
        lambda: TrackedClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(500))
        ),
    )

    with pytest.raises(DeliveryError):
        deliver_incident(make_state(), EVENT, secrets=make_secrets())

    assert closed == [True]


def test_a_rerun_of_the_same_incident_creates_no_second_ticket(monkeypatch):
    tickets = []

    def handler(request):
        if request.url.host == "hooks.slack.com":
            return httpx.Response(200, text="ok")

        if request.method == "GET":
            return httpx.Response(200, json={"issues": [{"key": k} for k in tickets]})

        tickets.append("INC-1")
        return httpx.Response(201, json={"key": "INC-1"})

    monkeypatch.setattr(
        delivery_module,
        "create_http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )

    first = deliver_incident(make_state(), EVENT, secrets=make_secrets())
    second = deliver_incident(make_state(), EVENT, secrets=make_secrets())

    assert first.summary().endswith("created:INC-1")
    assert second.summary().endswith("existing:INC-1")
    assert tickets == ["INC-1"]


def test_nothing_secret_appears_in_logs_or_errors(monkeypatch, caplog):
    monkeypatch.setattr(
        delivery_module,
        "create_http_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(401, text=SECRET))
        ),
    )

    with caplog.at_level(logging.DEBUG), pytest.raises(DeliveryError) as error:
        deliver_incident(make_state(), EVENT, secrets=make_secrets())

    combined = caplog.text + str(error.value)

    assert WEBHOOK not in combined
    assert "TPLACEHOLDER" not in combined
    assert TOKEN not in combined
    assert SECRET not in combined


# --- result types -----------------------------------------------------------------


def test_result_ok_requires_every_destination():
    good = DestinationResult("a", True, "sent")
    bad = DestinationResult("b", False, "CODE")

    assert DeliveryResult((good,)).ok
    assert not DeliveryResult((good, bad)).ok


def test_fallback_reports_are_delivered_with_a_warning_for_humans():
    slack, jira = FakeSlack(), FakeJira()

    deliver_incident(
        make_state(analysis_mode="fallback", error="ANALYSIS_FAILED:NOT_CONFIGURED"),
        EVENT,
        secrets=make_secrets(),
        slack_client=slack,
        jira_client=jira,
    )

    assert "AI analysis was unavailable" in json.dumps(slack.messages[0])
    assert jira.calls[0][1].analysis_mode == "fallback"


# --- idempotency store ------------------------------------------------------------


def incident_key():
    from responder_lambda.integrations.context import compute_incident_key

    return compute_incident_key(EVENT)


def test_successes_are_recorded_in_the_store():
    from responder_lambda.integrations.idempotency import InMemoryDeliveryStore

    store = InMemoryDeliveryStore()

    deliver_incident(
        make_state(),
        EVENT,
        secrets=make_secrets(),
        slack_client=FakeSlack(),
        jira_client=FakeJira(),
        store=store,
    )

    assert store.get_delivery(incident_key(), "slack") == "sent"
    assert store.get_delivery(incident_key(), "jira") == "created:INC-1"


def test_a_retry_after_a_jira_failure_does_not_post_to_slack_again():
    from responder_lambda.integrations.idempotency import InMemoryDeliveryStore

    store = InMemoryDeliveryStore()
    slack = FakeSlack()
    jira = FakeJira(error=IntegrationError("JIRA_HTTP_500"))

    with pytest.raises(DeliveryError):
        deliver_incident(
            make_state(),
            EVENT,
            secrets=make_secrets(),
            slack_client=slack,
            jira_client=jira,
            store=store,
        )

    jira.error = None
    result = deliver_incident(
        make_state(),
        EVENT,
        secrets=make_secrets(),
        slack_client=slack,
        jira_client=jira,
        store=store,
    )

    assert len(slack.messages) == 1
    assert result.summary() == "slack=skipped:sent jira=created:INC-1"


def test_a_failed_destination_is_not_recorded():
    from responder_lambda.integrations.idempotency import InMemoryDeliveryStore

    store = InMemoryDeliveryStore()

    with pytest.raises(DeliveryError):
        deliver_incident(
            make_state(),
            EVENT,
            secrets=make_secrets(),
            slack_client=FakeSlack(error=IntegrationError("SLACK_TIMEOUT")),
            jira_client=FakeJira(),
            store=store,
        )

    assert store.get_delivery(incident_key(), "slack") is None
    assert store.get_delivery(incident_key(), "jira") == "created:INC-1"


def test_a_fully_delivered_incident_sends_nothing_and_needs_no_secrets(monkeypatch):
    from responder_lambda.integrations.idempotency import InMemoryDeliveryStore

    store = InMemoryDeliveryStore()
    store.record_delivery(incident_key(), "slack", "sent")
    store.record_delivery(incident_key(), "jira", "created:INC-4")

    def forbidden(*args, **kwargs):
        raise AssertionError("must not be called")

    monkeypatch.setattr(delivery_module, "load_integration_secrets", forbidden)
    monkeypatch.setattr(delivery_module, "create_http_client", forbidden)

    result = deliver_incident(make_state(), EVENT, secret_id="x", store=store)

    assert result.ok
    assert result.summary() == "slack=skipped:sent jira=skipped:created:INC-4"


def test_a_different_incident_is_not_skipped():
    from responder_lambda.integrations.idempotency import InMemoryDeliveryStore

    store = InMemoryDeliveryStore()
    store.record_delivery("some-other-key", "slack", "sent")
    slack = FakeSlack()

    deliver_incident(
        make_state(),
        EVENT,
        secrets=make_secrets(),
        slack_client=slack,
        jira_client=FakeJira(),
        store=store,
    )

    assert len(slack.messages) == 1


def test_delivery_works_without_a_store():
    result = deliver_incident(
        make_state(),
        EVENT,
        secrets=make_secrets(),
        slack_client=FakeSlack(),
        jira_client=FakeJira(),
    )

    assert result.summary() == "slack=sent jira=created:INC-1"


class BrokenStore:
    def get_delivery(self, incident_key, destination):
        raise RuntimeError(f"table down {SECRET}")

    def record_delivery(self, incident_key, destination, detail):
        raise RuntimeError(f"table down {SECRET}")


def test_a_broken_store_never_blocks_delivery_and_is_logged_safely(caplog):
    slack, jira = FakeSlack(), FakeJira()

    with caplog.at_level(logging.WARNING):
        result = deliver_incident(
            make_state(),
            EVENT,
            secrets=make_secrets(),
            slack_client=slack,
            jira_client=jira,
            store=BrokenStore(),
        )

    assert result.summary() == "slack=sent jira=created:INC-1"
    assert len(slack.messages) == 1
    assert "Delivery store read failed: RuntimeError" in caplog.text
    assert "Delivery store write failed: RuntimeError" in caplog.text
    assert SECRET not in caplog.text


def test_only_the_missing_destination_needs_secrets_and_clients(monkeypatch):
    from responder_lambda.integrations.idempotency import InMemoryDeliveryStore

    store = InMemoryDeliveryStore()
    store.record_delivery(incident_key(), "slack", "sent")
    jira = FakeJira()

    deliver_incident(
        make_state(),
        EVENT,
        secrets=make_secrets(),
        jira_client=jira,
        store=store,
    )

    assert len(jira.calls) == 1
