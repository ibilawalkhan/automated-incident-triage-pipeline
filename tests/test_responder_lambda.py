import importlib.util
import json
import logging
import sys
from pathlib import Path

import pytest

module_path = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "responder_lambda"
    / "lambda_function.py"
)

spec = importlib.util.spec_from_file_location(
    "responder_lambda_under_test", module_path
)

lambda_function = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lambda_function)


def create_valid_record(message_id="test-message-001"):
    incident = {
        "source": "aws.cloudwatch",
        "detail-type": "CloudWatch Alarm State Change",
        "region": "ap-southeast-2",
        "detail": {
            "alarmName": "IncidentTriage-TestAlarm",
            "state": {"value": "ALARM"},
        },
    }

    return {"messageId": message_id, "body": json.dumps(incident)}


def test_process_valid_incident():
    record = create_valid_record()

    # Should process successfully without raising an exception.
    lambda_function.process_incident(record)


def test_process_incident_rejects_missing_body():
    record = {"messageId": "test-001"}

    try:
        lambda_function.process_incident(record)
        assert False, "Expected ValueError"
    except ValueError as error:
        assert "body is missing or invalid" in str(error)


def test_process_incident_rejects_invalid_json():
    record = {"messageId": "test-002", "body": "{invalid-json}"}

    try:
        lambda_function.process_incident(record)
        assert False, "Expected ValueError"
    except ValueError as error:
        assert "invalid JSON" in str(error)


def test_process_incident_rejects_unexpected_source():
    incident = json.loads(create_valid_record()["body"])
    incident["source"] = "unexpected.source"

    record = {"messageId": "test-003", "body": json.dumps(incident)}

    try:
        lambda_function.process_incident(record)
        assert False, "Expected ValueError"
    except ValueError as error:
        assert "Unexpected event source" in str(error)


def test_process_incident_rejects_unexpected_event_type():
    incident = json.loads(create_valid_record()["body"])
    incident["detail-type"] = "Unexpected Event"

    record = {"messageId": "test-004", "body": json.dumps(incident)}

    try:
        lambda_function.process_incident(record)
        assert False, "Expected ValueError"
    except ValueError as error:
        assert "Unexpected event type" in str(error)


def test_process_incident_rejects_missing_alarm_name():
    incident = json.loads(create_valid_record()["body"])
    incident["detail"]["alarmName"] = ""

    record = {"messageId": "test-005", "body": json.dumps(incident)}

    try:
        lambda_function.process_incident(record)
        assert False, "Expected ValueError"
    except ValueError as error:
        assert "Alarm name is missing" in str(error)


def test_lambda_handler_processes_valid_sqs_message():
    event = {"Records": [create_valid_record()]}

    response = lambda_function.lambda_handler(event, None)

    assert response == {"batchItemFailures": []}


def test_lambda_handler_reports_invalid_message():
    event = {"Records": [{"messageId": "bad-message-001", "body": "{invalid-json}"}]}

    response = lambda_function.lambda_handler(event, None)

    assert response == {"batchItemFailures": [{"itemIdentifier": "bad-message-001"}]}


def test_lambda_handler_processes_valid_and_invalid_messages():
    event = {
        "Records": [
            create_valid_record("valid-message"),
            {"messageId": "invalid-message", "body": "{invalid-json}"},
        ]
    }

    response = lambda_function.lambda_handler(event, None)

    assert response == {"batchItemFailures": [{"itemIdentifier": "invalid-message"}]}


def test_lambda_handler_handles_empty_batch():
    response = lambda_function.lambda_handler({"Records": []}, None)

    assert response == {"batchItemFailures": []}


def test_lambda_handler_rejects_failed_message_without_id():
    event = {"Records": [{"body": "{invalid-json}"}]}

    try:
        lambda_function.lambda_handler(event, None)
        assert False, "Expected ValueError"
    except ValueError:
        pass


# --- Optional AI analysis (off by default) -----------------------------------

SECRET_TEXT = "hunter2 internal log text"


class FakeReport:
    def __init__(self):
        self.severity = "P3"
        self.summary = f"summary containing {SECRET_TEXT}"
        self.hypotheses = [object(), object()]


def make_state(**overrides):
    state = {
        "event": {},
        "evidence_bundle": {"ignored": False},
        "incident_report": FakeReport(),
        "analysis_mode": "ai",
        "validation_errors": ["HYPOTHESIS_1_REMOVED"],
        "error": None,
    }
    state.update(overrides)
    return state


@pytest.fixture
def analysis_calls(monkeypatch):
    calls = []

    def fake_analyze_alarm(event, **kwargs):
        calls.append((event, kwargs))
        return make_state()

    monkeypatch.setattr("responder_lambda.ai.graph.analyze_alarm", fake_analyze_alarm)
    return calls


@pytest.fixture
def analysis_on(monkeypatch):
    monkeypatch.setenv(lambda_function.AI_ANALYSIS_ENV, "true")


@pytest.fixture(autouse=True)
def analysis_off_by_default(monkeypatch):
    monkeypatch.delenv(lambda_function.AI_ANALYSIS_ENV, raising=False)
    monkeypatch.delenv(lambda_function.DELIVERY_ENV, raising=False)
    monkeypatch.delenv(lambda_function.SECRET_ID_ENV, raising=False)


def test_analysis_is_off_by_default(analysis_calls):
    lambda_function.process_incident(create_valid_record())

    assert analysis_calls == []


@pytest.mark.parametrize("value", ["", "false", "True", "TRUE", "1", "yes", " true"])
def test_only_the_exact_value_true_enables_analysis(monkeypatch, analysis_calls, value):
    monkeypatch.setenv(lambda_function.AI_ANALYSIS_ENV, value)

    lambda_function.process_incident(create_valid_record())

    assert analysis_calls == []


def test_analysis_modules_are_not_imported_when_off(monkeypatch):
    """The deployed zip holds only lambda_function.py, so off must not import."""

    monkeypatch.setitem(sys.modules, "responder_lambda.ai.graph", None)

    response = lambda_function.lambda_handler(
        {"Records": [create_valid_record()]}, None
    )

    assert response == {"batchItemFailures": []}


def test_file_loads_when_the_analysis_modules_are_not_packaged(monkeypatch):
    """Simulates the deployed zip: only lambda_function.py, nothing else.

    A top-level import of the analysis code would fail here, at load time,
    and every incident message would fail on a cold start.
    """

    monkeypatch.setitem(sys.modules, "responder_lambda.ai.graph", None)
    monkeypatch.setitem(sys.modules, "responder_lambda.ai", None)

    fresh_spec = importlib.util.spec_from_file_location(
        "responder_lambda_fresh_load", module_path
    )
    fresh_module = importlib.util.module_from_spec(fresh_spec)
    fresh_spec.loader.exec_module(fresh_module)

    response = fresh_module.lambda_handler({"Records": [create_valid_record()]}, None)

    assert response == {"batchItemFailures": []}


def test_analysis_runs_with_the_event_and_context(analysis_on, analysis_calls):
    context = object()

    lambda_function.process_incident(create_valid_record(), context)

    event, kwargs = analysis_calls[0]

    assert event["detail"]["alarmName"] == "IncidentTriage-TestAlarm"
    assert kwargs == {"context": context}


def test_handler_passes_its_context_through(analysis_on, analysis_calls):
    context = object()

    lambda_function.lambda_handler({"Records": [create_valid_record()]}, context)

    assert analysis_calls[0][1]["context"] is context


def test_validation_failures_never_start_analysis(analysis_on, analysis_calls):
    event = {"Records": [{"messageId": "bad", "body": "{invalid-json}"}]}

    response = lambda_function.lambda_handler(event, None)

    assert analysis_calls == []
    assert response == {"batchItemFailures": [{"itemIdentifier": "bad"}]}


def test_only_safe_fields_are_logged(analysis_on, analysis_calls, caplog):
    with caplog.at_level(logging.INFO):
        lambda_function.process_incident(create_valid_record())

    assert "AI analysis mode: ai" in caplog.text
    assert "Report severity: P3" in caplog.text
    assert "Report hypotheses: 2" in caplog.text
    assert "Validation findings: 1" in caplog.text
    assert "Analysis error code: None" in caplog.text
    assert SECRET_TEXT not in caplog.text
    assert "hunter2" not in caplog.text


def test_fallback_mode_and_error_code_are_logged(monkeypatch, analysis_on, caplog):
    monkeypatch.setattr(
        "responder_lambda.ai.graph.analyze_alarm",
        lambda event, **kwargs: make_state(
            analysis_mode="fallback", error="ANALYSIS_FAILED:NOT_CONFIGURED"
        ),
    )

    with caplog.at_level(logging.INFO):
        lambda_function.process_incident(create_valid_record())

    assert "AI analysis mode: fallback" in caplog.text
    assert "ANALYSIS_FAILED:NOT_CONFIGURED" in caplog.text


def test_ignored_event_logs_a_skip_and_no_report_fields(
    monkeypatch, analysis_on, caplog
):
    monkeypatch.setattr(
        "responder_lambda.ai.graph.analyze_alarm",
        lambda event, **kwargs: {
            "event": event,
            "evidence_bundle": {"ignored": True},
            "incident_report": None,
        },
    )

    with caplog.at_level(logging.INFO):
        lambda_function.process_incident(create_valid_record())

    assert "AI analysis skipped" in caplog.text
    assert "Report severity" not in caplog.text


def test_missing_report_does_not_crash_logging(monkeypatch, analysis_on, caplog):
    monkeypatch.setattr(
        "responder_lambda.ai.graph.analyze_alarm",
        lambda event, **kwargs: make_state(incident_report=None),
    )

    with caplog.at_level(logging.INFO):
        lambda_function.process_incident(create_valid_record())

    assert "Report severity: None" in caplog.text
    assert "Report hypotheses: 0" in caplog.text


def test_evidence_collection_failure_fails_the_message(monkeypatch, analysis_on):
    def broken(event, **kwargs):
        raise RuntimeError("AWS unavailable")

    monkeypatch.setattr("responder_lambda.ai.graph.analyze_alarm", broken)

    response = lambda_function.lambda_handler(
        {"Records": [create_valid_record("retry-me")]}, None
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "retry-me"}]}


def test_one_failed_analysis_does_not_block_other_messages(monkeypatch, analysis_on):
    def flaky(event, **kwargs):
        if event["detail"]["alarmName"] == "BrokenAlarm":
            raise RuntimeError("AWS unavailable")
        return make_state()

    monkeypatch.setattr("responder_lambda.ai.graph.analyze_alarm", flaky)

    broken = json.loads(create_valid_record()["body"])
    broken["detail"]["alarmName"] = "BrokenAlarm"

    response = lambda_function.lambda_handler(
        {
            "Records": [
                {"messageId": "broken", "body": json.dumps(broken)},
                create_valid_record("fine"),
            ]
        },
        None,
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "broken"}]}


def test_missing_analysis_modules_fail_the_message_loudly(monkeypatch, analysis_on):
    monkeypatch.setitem(sys.modules, "responder_lambda.ai.graph", None)

    response = lambda_function.lambda_handler(
        {"Records": [create_valid_record("not-packaged")]}, None
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "not-packaged"}]}


# --- Optional delivery to Slack and Jira (off by default) ---------------------------


@pytest.fixture
def delivery_on(monkeypatch, analysis_on):
    monkeypatch.setenv(lambda_function.DELIVERY_ENV, "true")
    monkeypatch.setenv(lambda_function.SECRET_ID_ENV, "incident-copilot/integrations")


@pytest.fixture
def delivery_calls(monkeypatch):
    calls = []

    def fake_deliver(state, event, **kwargs):
        calls.append((state, event, kwargs))

    monkeypatch.setattr(
        "responder_lambda.integrations.delivery.deliver_incident", fake_deliver
    )
    return calls


def test_delivery_is_off_by_default_even_when_analysis_is_on(
    analysis_on, analysis_calls, delivery_calls
):
    lambda_function.process_incident(create_valid_record())

    assert len(analysis_calls) == 1
    assert delivery_calls == []


@pytest.mark.parametrize("value", ["", "false", "True", "TRUE", "1", "yes", " true"])
def test_only_the_exact_value_true_enables_delivery(
    monkeypatch, analysis_on, analysis_calls, delivery_calls, value
):
    monkeypatch.setenv(lambda_function.DELIVERY_ENV, value)

    lambda_function.process_incident(create_valid_record())

    assert delivery_calls == []


def test_delivery_receives_the_final_state_the_event_and_the_secret_name(
    delivery_on, analysis_calls, delivery_calls
):
    lambda_function.process_incident(create_valid_record())

    state, event, kwargs = delivery_calls[0]

    assert state["analysis_mode"] == "ai"
    assert event["detail"]["alarmName"] == "IncidentTriage-TestAlarm"
    assert kwargs == {"secret_id": "incident-copilot/integrations"}


def test_delivery_runs_after_analysis(delivery_on, monkeypatch):
    order = []

    monkeypatch.setattr(
        "responder_lambda.ai.graph.analyze_alarm",
        lambda event, **kwargs: order.append("analysis") or make_state(),
    )
    monkeypatch.setattr(
        "responder_lambda.integrations.delivery.deliver_incident",
        lambda state, event, **kwargs: order.append("delivery"),
    )

    lambda_function.process_incident(create_valid_record())

    assert order == ["analysis", "delivery"]


def test_delivery_without_analysis_fails_the_message_and_runs_nothing(
    monkeypatch, analysis_calls, delivery_calls
):
    monkeypatch.setenv(lambda_function.DELIVERY_ENV, "true")
    monkeypatch.setenv(lambda_function.SECRET_ID_ENV, "x")

    response = lambda_function.lambda_handler(
        {"Records": [create_valid_record("misconfigured")]}, None
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "misconfigured"}]}
    assert analysis_calls == []
    assert delivery_calls == []


def test_delivery_without_a_secret_name_fails_before_any_model_cost(
    monkeypatch, analysis_on, analysis_calls, delivery_calls
):
    monkeypatch.setenv(lambda_function.DELIVERY_ENV, "true")

    response = lambda_function.lambda_handler(
        {"Records": [create_valid_record("no-secret")]}, None
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "no-secret"}]}
    assert analysis_calls == []
    assert delivery_calls == []


def test_a_delivery_failure_fails_the_message_so_sqs_retries_it(
    delivery_on, analysis_calls, monkeypatch, caplog
):
    from responder_lambda.integrations.delivery import (
        DeliveryError,
        DeliveryResult,
        DestinationResult,
    )

    def failing(state, event, **kwargs):
        raise DeliveryError(
            DeliveryResult((DestinationResult("slack", False, "SLACK_HTTP_404"),))
        )

    monkeypatch.setattr(
        "responder_lambda.integrations.delivery.deliver_incident", failing
    )

    with caplog.at_level(logging.INFO):
        response = lambda_function.lambda_handler(
            {"Records": [create_valid_record("retry-me")]}, None
        )

    assert response == {"batchItemFailures": [{"itemIdentifier": "retry-me"}]}
    assert "DELIVERY_FAILED slack=SLACK_HTTP_404" in caplog.text


def test_a_delivery_failure_does_not_block_other_messages(
    delivery_on, analysis_calls, monkeypatch
):
    def flaky(state, event, **kwargs):
        if event["detail"]["alarmName"] == "BrokenAlarm":
            raise RuntimeError("down")

    monkeypatch.setattr(
        "responder_lambda.integrations.delivery.deliver_incident", flaky
    )

    broken = json.loads(create_valid_record()["body"])
    broken["detail"]["alarmName"] = "BrokenAlarm"

    response = lambda_function.lambda_handler(
        {
            "Records": [
                {"messageId": "broken", "body": json.dumps(broken)},
                create_valid_record("fine"),
            ]
        },
        None,
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "broken"}]}


def test_an_analysis_failure_means_nothing_is_delivered(
    delivery_on, delivery_calls, monkeypatch
):
    def broken(event, **kwargs):
        raise RuntimeError("AWS unavailable")

    monkeypatch.setattr("responder_lambda.ai.graph.analyze_alarm", broken)

    response = lambda_function.lambda_handler(
        {"Records": [create_valid_record("analysis-down")]}, None
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "analysis-down"}]}
    assert delivery_calls == []


def test_ignored_events_are_passed_on_and_the_delivery_layer_skips_them(
    delivery_on, delivery_calls, monkeypatch
):
    monkeypatch.setattr(
        "responder_lambda.ai.graph.analyze_alarm",
        lambda event, **kwargs: {
            "event": event,
            "evidence_bundle": {"ignored": True},
            "incident_report": None,
        },
    )

    lambda_function.process_incident(create_valid_record())

    assert delivery_calls[0][0]["evidence_bundle"] == {"ignored": True}


def test_validation_failures_never_start_delivery(
    delivery_on, delivery_calls, analysis_calls
):
    response = lambda_function.lambda_handler(
        {"Records": [{"messageId": "bad", "body": "{invalid-json}"}]}, None
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "bad"}]}
    assert delivery_calls == []


def test_integration_modules_are_not_imported_when_delivery_is_off(
    monkeypatch, analysis_on, analysis_calls
):
    monkeypatch.setitem(sys.modules, "responder_lambda.integrations", None)
    monkeypatch.setitem(sys.modules, "responder_lambda.integrations.delivery", None)

    response = lambda_function.lambda_handler(
        {"Records": [create_valid_record()]}, None
    )

    assert response == {"batchItemFailures": []}


def test_file_loads_when_the_integration_modules_are_not_packaged(monkeypatch):
    monkeypatch.setitem(sys.modules, "responder_lambda.integrations", None)
    monkeypatch.setitem(sys.modules, "responder_lambda.integrations.delivery", None)

    fresh_spec = importlib.util.spec_from_file_location(
        "responder_lambda_fresh_load_two", module_path
    )
    fresh_module = importlib.util.module_from_spec(fresh_spec)
    fresh_spec.loader.exec_module(fresh_module)

    response = fresh_module.lambda_handler({"Records": [create_valid_record()]}, None)

    assert response == {"batchItemFailures": []}


def test_missing_integration_modules_fail_the_message_loudly(
    delivery_on, analysis_calls, monkeypatch
):
    monkeypatch.setitem(sys.modules, "responder_lambda.integrations.delivery", None)

    response = lambda_function.lambda_handler(
        {"Records": [create_valid_record("not-packaged")]}, None
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "not-packaged"}]}
