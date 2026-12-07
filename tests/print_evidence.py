import json
from pathlib import Path
from unittest.mock import Mock

from responder_lambda.config import EvidenceConfig
from responder_lambda.evidence.collector import collect_evidence

fixture = Path(__file__).parent / "fixtures" / "cloudwatch_alarm.json"

event = json.loads(fixture.read_text(encoding="utf-8"))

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
            "StateValue": "ALARM",
        }
    ]
}

cloudwatch.get_metric_data.return_value = {
    "MetricDataResults": [
        {
            "Id": "m0",
            "Timestamps": [],
            "Values": [],
            "StatusCode": "Complete",
        },
        {
            "Id": "m1",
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
            "message": "ERROR password=my-secret-password",
        },
    ]
}

report = collect_evidence(
    event,
    cloudwatch_client=cloudwatch,
    logs_client=logs,
    config=EvidenceConfig(),
)

print(json.dumps(report, indent=2, default=str))
