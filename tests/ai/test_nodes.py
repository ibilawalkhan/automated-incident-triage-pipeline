from unittest.mock import Mock

import pytest

from responder_lambda.ai.nodes import collect_evidence_node
from responder_lambda.ai.state import IncidentAnalysisState
from responder_lambda.config import EvidenceConfig


@pytest.fixture
def alarm_event():
    return {
        "source": "aws.cloudwatch",
        "detail-type": "CloudWatch Alarm State Change",
        "region": "ap-southeast-2",
        "detail": {
            "alarmName": "incident-triage-lambda-error-alarm",
            "state": {
                "value": "ALARM",
            },
        },
    }


@pytest.fixture
def workflow_state(alarm_event):
    return IncidentAnalysisState(event=alarm_event)


@pytest.fixture
def evidence_bundle():
    return {
        "ignored": False,
        "alarm_name": "incident-triage-lambda-error-alarm",
        "region": "ap-southeast-2",
        "function_name": "incident-triage-chaos-lambda",
        "breach_time": "2026-11-11T06:49:36+00:00",
        "evidence": [
            {
                "evidence_id": "E1",
                "type": "alarm_configuration",
            },
            {
                "evidence_id": "E2",
                "type": "metric",
            },
            {
                "evidence_id": "E3",
                "type": "log",
                "example": "Simulated Lambda failure",
                "untrusted": True,
            },
        ],
        "warnings": [],
        "evidence_limited": False,
    }


def test_collects_evidence_successfully(
    workflow_state,
    evidence_bundle,
    monkeypatch,
):
    collector = Mock(return_value=evidence_bundle)

    monkeypatch.setattr(
        "responder_lambda.ai.nodes.collect_evidence",
        collector,
    )

    result = collect_evidence_node(workflow_state)

    assert result["evidence_bundle"] == evidence_bundle
    assert result["incident_report"] is None
    assert result["validation_errors"] == []
    assert result["error"] is None

    collector.assert_called_once()


def test_injects_aws_clients_and_configuration(
    workflow_state,
    evidence_bundle,
    monkeypatch,
):
    collector = Mock(return_value=evidence_bundle)

    monkeypatch.setattr(
        "responder_lambda.ai.nodes.collect_evidence",
        collector,
    )

    cloudwatch_client = Mock()
    logs_client = Mock()
    config = EvidenceConfig()

    collect_evidence_node(
        workflow_state,
        cloudwatch_client=cloudwatch_client,
        logs_client=logs_client,
        config=config,
    )

    collector.assert_called_once_with(
        event=workflow_state["event"],
        cloudwatch_client=cloudwatch_client,
        logs_client=logs_client,
        config=config,
    )


def test_preserves_evidence_ids_and_warnings(
    workflow_state,
    evidence_bundle,
    monkeypatch,
):
    evidence_bundle["warnings"] = ["METRIC_COLLECTION_FAILED:ClientError"]

    monkeypatch.setattr(
        "responder_lambda.ai.nodes.collect_evidence",
        Mock(return_value=evidence_bundle),
    )

    result = collect_evidence_node(workflow_state)

    returned_bundle = result["evidence_bundle"]

    assert [item["evidence_id"] for item in returned_bundle["evidence"]] == [
        "E1",
        "E2",
        "E3",
    ]

    assert returned_bundle["warnings"] == ["METRIC_COLLECTION_FAILED:ClientError"]


def test_preserves_untrusted_log_marker(
    workflow_state,
    evidence_bundle,
    monkeypatch,
):
    monkeypatch.setattr(
        "responder_lambda.ai.nodes.collect_evidence",
        Mock(return_value=evidence_bundle),
    )

    result = collect_evidence_node(workflow_state)

    log_evidence = next(
        item for item in result["evidence_bundle"]["evidence"] if item["type"] == "log"
    )

    assert log_evidence["untrusted"] is True


def test_handles_ignored_recovery_event(
    workflow_state,
    monkeypatch,
):
    ignored_bundle = {
        "ignored": True,
        "reason": "Alarm is not in ALARM state",
    }

    collector = Mock(return_value=ignored_bundle)

    monkeypatch.setattr(
        "responder_lambda.ai.nodes.collect_evidence",
        collector,
    )

    result = collect_evidence_node(workflow_state)

    assert result["evidence_bundle"]["ignored"] is True
    assert result["incident_report"] is None
    assert result["validation_errors"] == []
    assert result["error"] is None

    collector.assert_called_once()


def test_propagates_evidence_collection_failure(
    workflow_state,
    monkeypatch,
):
    collector = Mock(side_effect=RuntimeError("Evidence collection failed"))

    monkeypatch.setattr(
        "responder_lambda.ai.nodes.collect_evidence",
        collector,
    )

    with pytest.raises(
        RuntimeError,
        match="Evidence collection failed",
    ):
        collect_evidence_node(workflow_state)

    collector.assert_called_once()
