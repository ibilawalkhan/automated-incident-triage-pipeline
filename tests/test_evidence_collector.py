import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "src" / "responder_lambda"),
)

from config import EvidenceConfig
from evidence.collector import (
    collect_evidence,
    validate_event,
)

FIXTURE = Path(__file__).parent / "fixtures" / "cloudwatch_alarm.json"


def load_event():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def create_clients():
    cloudwatch = Mock()
    logs = Mock()

    cloudwatch.describe_alarms.return_value = {
        "MetricAlarms": [
            {
                "AlarmName": "incident-triage-lambda-error-alarm",
                "Namespace": "AWS/Lambda",
                "MetricName": "Errors",
                "Dimensions": [
                    {
                        "Name": "FunctionName",
                        "Value": "incident-triage-chaos-lambda",
                    }
                ],
                "Statistic": "Sum",
                "Period": 60,
                "Threshold": 1.0,
                "ComparisonOperator": "GreaterThanOrEqualToThreshold",
                "EvaluationPeriods": 1,
                "StateValue": "OK",
            }
        ]
    }

    cloudwatch.get_metric_data.return_value = {
        "MetricDataResults": [
            {
                "Id": "m0",
                "Label": "Errors",
                "Timestamps": [],
                "Values": [],
                "StatusCode": "Complete",
            },
            {
                "Id": "m1",
                "Label": "Invocations",
                "Timestamps": [],
                "Values": [],
                "StatusCode": "Complete",
            },
        ]
    }

    logs.filter_log_events.return_value = {
        "events": [
            {
                "timestamp": 1794379715000,
                "message": "TEST INCIDENT: Simulated Lambda failure",
            },
            {
                "timestamp": 1794379716000,
                "message": "TEST INCIDENT: Simulated Lambda failure",
            },
            {
                "timestamp": 1794379717000,
                "message": "password=my-secret-password",
            },
        ]
    }

    return cloudwatch, logs


def test_validates_alarm_event():
    result = validate_event(load_event())

    assert result["ignored"] is False
    assert result["alarm_name"] == ("incident-triage-lambda-error-alarm")
    assert result["region"] == "ap-southeast-2"


def test_ignores_recovery_events():
    event = load_event()
    event["detail"]["state"]["value"] = "OK"

    result = validate_event(event)

    assert result["ignored"] is True


def test_rejects_invalid_event_source():
    event = load_event()
    event["source"] = "unexpected.source"

    with pytest.raises(ValueError):
        validate_event(event)


def test_rejects_missing_timestamp():
    event = load_event()
    event.pop("time")

    with pytest.raises((ValueError, TypeError)):
        validate_event(event)


def test_collects_alarm_metrics_and_logs():
    cloudwatch, logs = create_clients()

    result = collect_evidence(
        load_event(),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        config=EvidenceConfig(),
    )

    assert result["function_name"] == ("incident-triage-chaos-lambda")

    assert len(result["evidence"]) >= 3

    assert result["evidence"][0]["type"] == ("alarm_configuration")

    assert any(item["type"] == "metric" for item in result["evidence"])

    assert any(item["type"] == "log" for item in result["evidence"])

    ids = [item["evidence_id"] for item in result["evidence"]]

    assert ids == [f"E{index}" for index in range(1, len(ids) + 1)]


def test_redacts_logs_before_returning_evidence():
    cloudwatch, logs = create_clients()

    result = collect_evidence(
        load_event(),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
    )

    serialized = json.dumps(result)

    assert "my-secret-password" not in serialized


def test_does_not_call_aws_for_ok_event():
    event = load_event()
    event["detail"]["state"]["value"] = "OK"

    cloudwatch, logs = create_clients()

    result = collect_evidence(
        event,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
    )

    assert result["ignored"] is True
    cloudwatch.describe_alarms.assert_not_called()
    logs.filter_log_events.assert_not_called()
