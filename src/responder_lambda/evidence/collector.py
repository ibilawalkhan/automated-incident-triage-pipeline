from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from responder_lambda.config import EvidenceConfig

from responder_lambda.evidence.condenser import condense_logs
from responder_lambda.evidence.redactor import redact_text


class EvidenceCollectionError(Exception):
    """Raised when essential alarm evidence cannot be retrieved."""


def parse_timestamp(value: str) -> datetime:
    """Require an unambiguous timestamp for incident correlation."""

    if not isinstance(value, str):
        raise TypeError("Incident timestamp must be a string")

    timestamp = datetime.fromisoformat(value)

    if timestamp.tzinfo is None:
        raise ValueError("Incident timestamp must include a timezone")

    return timestamp.astimezone(UTC)


def validate_event(event: dict) -> dict:
    """Accept only genuine CloudWatch alarm transition events."""

    if not isinstance(event, dict):
        raise TypeError("Event must be a dictionary")

    if event.get("source") != "aws.cloudwatch":
        raise ValueError("Unexpected event source")

    if event.get("detail-type") != "CloudWatch Alarm State Change":
        raise ValueError("Unexpected event type")

    detail = event.get("detail")

    if not isinstance(detail, dict):
        raise TypeError("Event detail is missing")

    alarm_name = detail.get("alarmName")
    state = detail.get("state")

    if not isinstance(alarm_name, str) or not alarm_name:
        raise ValueError("Alarm name is missing")

    if not isinstance(state, dict):
        raise TypeError("Alarm state is invalid")

    state_value = state.get("value")

    if not isinstance(state_value, str) or not state_value:
        raise ValueError("Alarm state value is missing")

    if state_value != "ALARM":
        return {"ignored": True, "reason": "Alarm is not in ALARM state"}

    region = event.get("region")

    if not isinstance(region, str) or not region:
        raise ValueError("AWS region is missing")

    timestamp_value = state.get("timestamp") or event.get("time")
    breach_time = parse_timestamp(timestamp_value)

    return {
        "ignored": False,
        "alarm_name": alarm_name,
        "region": region,
        "breach_time": breach_time,
        "state_reason": state.get("reason", ""),
    }


def get_alarm_configuration(
    cloudwatch: Any,
    alarm_name: str,
) -> dict:
    """Retrieve the metric dimensions needed to identify the workload."""
    print(f"Retrieving alarm configuration for: {alarm_name}")

    response = cloudwatch.describe_alarms(
        AlarmNames=[alarm_name],
        AlarmTypes=["MetricAlarm"],
    )
    print(f"DescribeAlarms response: {response}")

    alarms = response.get("MetricAlarms", [])

    if not alarms:
        raise EvidenceCollectionError(f"Metric alarm not found: {alarm_name}")

    alarm = alarms[0]

    required_fields = ("Namespace", "MetricName")

    if any(not alarm.get(field) for field in required_fields):
        raise EvidenceCollectionError(
            "Alarm does not expose a supported single-metric configuration"
        )

    dimensions = alarm.get("Dimensions", [])

    function_name = next(
        (
            dimension["Value"]
            for dimension in dimensions
            if dimension.get("Name") == "FunctionName"
        ),
        None,
    )

    return {
        "alarm_name": alarm_name,
        "namespace": alarm["Namespace"],
        "metric_name": alarm["MetricName"],
        "dimensions": dimensions,
        "function_name": function_name,
        "statistic": alarm.get("Statistic", "Sum"),
        "period": alarm.get("Period", 60),
        "threshold": alarm.get("Threshold"),
        "comparison_operator": alarm.get("ComparisonOperator"),
        "evaluation_periods": alarm.get("EvaluationPeriods"),
        "current_state": alarm.get("StateValue"),
    }


def collect_metrics(
    cloudwatch: Any,
    alarm: dict,
    breach_time: datetime,
    config: EvidenceConfig,
) -> list[dict]:
    """Retrieve the alarm metric and supporting Lambda metrics."""

    namespace = alarm["namespace"]
    dimensions = alarm["dimensions"]
    period = alarm["period"]

    metrics = [
        (alarm["metric_name"], alarm["statistic"]),
    ]

    if namespace == "AWS/Lambda" and alarm["function_name"]:
        for metric_name in ("Errors", "Invocations"):
            if metric_name not in [name for name, _ in metrics]:
                metrics.append((metric_name, "Sum"))

    queries = []

    for index, (metric_name, statistic) in enumerate(metrics):
        queries.append(
            {
                "Id": f"m{index}",
                "MetricStat": {
                    "Metric": {
                        "Namespace": namespace,
                        "MetricName": metric_name,
                        "Dimensions": dimensions,
                    },
                    "Period": period,
                    "Stat": statistic,
                },
                "ReturnData": True,
            }
        )

    response = cloudwatch.get_metric_data(
        MetricDataQueries=queries,
        StartTime=breach_time - timedelta(minutes=config.metric_window_minutes),
        EndTime=breach_time + timedelta(minutes=config.window_after_minutes),
        ScanBy="TimestampAscending",
    )
    print(f"GetMetricData response: {response}")

    metric_names = {f"m{index}": name for index, (name, _) in enumerate(metrics)}

    evidence = []

    for result in response.get("MetricDataResults", []):
        timestamps = result.get("Timestamps", [])
        values = result.get("Values", [])

        datapoints = [
            {
                "timestamp": timestamp.isoformat(),
                "value": value,
            }
            for timestamp, value in zip(timestamps, values)
        ]

        evidence.append(
            {
                "type": "metric",
                "metric_name": metric_names.get(result.get("Id")),
                "namespace": namespace,
                "datapoints": datapoints,
                "status": result.get("StatusCode"),
            }
        )

    return evidence


def collect_logs(
    logs_client: Any,
    function_name: str,
    breach_time: datetime,
    config: EvidenceConfig,
) -> list[dict]:
    """Retrieve a bounded window of sanitized Lambda execution logs."""

    log_group = f"/aws/lambda/{function_name}"

    start_time = breach_time - timedelta(minutes=config.log_window_minutes)
    end_time = breach_time + timedelta(minutes=config.window_after_minutes)

    response = logs_client.filter_log_events(
        logGroupName=log_group,
        startTime=int(start_time.timestamp() * 1000),
        endTime=int(end_time.timestamp() * 1000),
        limit=config.max_log_events,
    )
    print(f"FilterLogEvents response: {response}")

    raw_events = []

    for event in response.get("events", []):
        message = event.get("message", "")

        raw_events.append(
            {
                "message": redact_text(message),
                "timestamp": datetime.fromtimestamp(
                    event["timestamp"] / 1000,
                    tz=UTC,
                ).isoformat(),
            }
        )

    print(f"Filtered log events: {len(raw_events)}")
    return condense_logs(
        raw_events,
        max_total_bytes=config.max_log_evidence_bytes,
    )


def collect_evidence(
    event: dict,
    cloudwatch_client: Any = None,
    logs_client: Any = None,
    config: EvidenceConfig | None = None,
) -> dict:
    """Collect a bounded, sanitized evidence bundle for one alarm."""

    incident = validate_event(event)

    if incident["ignored"]:
        return incident

    config = config or EvidenceConfig.from_env()

    region = incident["region"]

    cloudwatch = cloudwatch_client or boto3.client(
        "cloudwatch",
        region_name=region,
    )

    logs = logs_client or boto3.client(
        "logs",
        region_name=region,
    )

    alarm = get_alarm_configuration(
        cloudwatch,
        incident["alarm_name"],
    )

    evidence = []
    warnings = []

    def add_evidence(item: dict) -> None:
        item["evidence_id"] = f"E{len(evidence) + 1}"
        evidence.append(item)

    add_evidence(
        {
            "type": "alarm_configuration",
            "data": alarm,
            "state_reason": incident["state_reason"],
            "breach_time": incident["breach_time"].isoformat(),
        }
    )

    try:
        metric_evidence = collect_metrics(
            cloudwatch,
            alarm,
            incident["breach_time"],
            config,
        )

        for item in metric_evidence:
            add_evidence(item)

    except (ClientError, BotoCoreError) as error:
        warnings.append(f"METRIC_COLLECTION_FAILED:{type(error).__name__}")

    if alarm["function_name"]:
        try:
            log_evidence = collect_logs(
                logs,
                alarm["function_name"],
                incident["breach_time"],
                config,
            )

            for item in log_evidence:
                add_evidence(
                    {
                        "type": "log",
                        "example": item["message"],
                        "signature": item["signature"],
                        "event_count": item["count"],
                        "timestamp": item["timestamp"],
                        "untrusted": True,
                    }
                )

        except (ClientError, BotoCoreError) as error:
            warnings.append(f"LOG_COLLECTION_FAILED:{type(error).__name__}")
    else:
        warnings.append("LAMBDA_FUNCTION_DIMENSION_NOT_FOUND")

    has_log_evidence = any(item["type"] == "log" for item in evidence)

    has_metric_data = any(
        item["type"] == "metric" and item["datapoints"] for item in evidence
    )

    return {
        "ignored": False,
        "alarm_name": incident["alarm_name"],
        "region": region,
        "function_name": alarm["function_name"],
        "breach_time": incident["breach_time"].isoformat(),
        "evidence": evidence,
        "warnings": warnings,
        "evidence_limited": not (has_log_evidence or has_metric_data),
    }
