import json
import logging
import os

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# AI analysis is opt-in. The deployment package may not contain the analysis
# modules yet, so they are imported only when this is exactly "true".
AI_ANALYSIS_ENV = "INCIDENT_AI_ANALYSIS"

# Delivery to Slack and Jira is a second opt-in. It needs the analysis switch and
# the name of the Secrets Manager secret that holds the integration credentials.
DELIVERY_ENV = "INCIDENT_DELIVERY"
SECRET_ID_ENV = "INTEGRATIONS_SECRET_ID"


def ai_analysis_enabled():
    return os.environ.get(AI_ANALYSIS_ENV) == "true"


def delivery_enabled():
    return os.environ.get(DELIVERY_ENV) == "true"


def check_delivery_settings():
    """Fail early and loudly on a half-configured delivery, before any AI cost."""

    if not ai_analysis_enabled():
        raise ValueError(f"{DELIVERY_ENV} requires {AI_ANALYSIS_ENV}")

    if not os.environ.get(SECRET_ID_ENV):
        raise ValueError(f"{DELIVERY_ENV} requires {SECRET_ID_ENV}")


def run_ai_analysis(incident, context):
    """Run the incident analysis workflow and log only safe summary fields.

    The report text is never logged: it is model output built from log data.
    Delivering the report is a later phase. Evidence collection errors are not
    caught here, so the caller fails the message and SQS retries it.
    """

    # Imported here so the Lambda still loads when the modules are not packaged.
    from responder_lambda.ai.graph import analyze_alarm

    state = analyze_alarm(incident, context=context)

    evidence_bundle = state.get("evidence_bundle") or {}

    if evidence_bundle.get("ignored"):
        logger.info("AI analysis skipped: the event does not need investigation.")
        return state

    report = state.get("incident_report")

    logger.info("AI analysis mode: %s", state.get("analysis_mode"))
    logger.info("Report severity: %s", getattr(report, "severity", None))
    logger.info("Report hypotheses: %s", len(getattr(report, "hypotheses", None) or []))
    logger.info("Validation findings: %s", len(state.get("validation_errors") or []))
    logger.info("Analysis error code: %s", state.get("error"))

    return state


def run_delivery(state, incident):
    """Send the finished report to Slack and Jira.

    A failure raises DeliveryError, so the caller fails the message and SQS
    retries it. The error text holds fixed codes only.
    """

    # Imported here so the Lambda still loads when the modules are not packaged.
    from responder_lambda.integrations.delivery import deliver_incident

    deliver_incident(state, incident, secret_id=os.environ.get(SECRET_ID_ENV))


def process_incident(record, context=None):
    """Validate and process one SQS incident message."""

    message_id = record.get("messageId", "Unknown")
    message_body = record.get("body")

    if not isinstance(message_body, str) or not message_body:
        raise ValueError("SQS message body is missing or invalid")

    try:
        incident = json.loads(message_body)
    except json.JSONDecodeError as error:
        raise ValueError("Message body contains invalid JSON") from error

    if not isinstance(incident, dict):
        raise TypeError("Event must be a JSON object")

    if incident.get("source") != "aws.cloudwatch":
        raise ValueError("Unexpected event source")

    if incident.get("detail-type") != "CloudWatch Alarm State Change":
        raise ValueError("Unexpected event type")

    detail = incident.get("detail")

    if not isinstance(detail, dict):
        raise TypeError("Event detail is missing or invalid")

    alarm_name = detail.get("alarmName")
    state = detail.get("state")
    region = incident.get("region")

    if not isinstance(alarm_name, str):
        raise TypeError("Alarm name must be a string")

    if not alarm_name:
        raise ValueError("Alarm name is missing")

    if not isinstance(state, dict):
        raise TypeError("Alarm state is missing or invalid")

    alarm_state = state.get("value")

    if not isinstance(alarm_state, str):
        raise TypeError("Alarm state value must be a string")

    if not alarm_state:
        raise ValueError("Alarm state value is missing")

    if not isinstance(region, str):
        raise TypeError("AWS region must be a string")

    if not region:
        raise ValueError("AWS region is missing")

    logger.info("Incident processed successfully.")
    logger.info("Message ID: %s", message_id)
    logger.info("Alarm name: %s", alarm_name)
    logger.info("Alarm state: %s", alarm_state)
    logger.info("Region: %s", region)

    if delivery_enabled():
        check_delivery_settings()

    if ai_analysis_enabled():
        state = run_ai_analysis(incident, context)

        if delivery_enabled():
            run_delivery(state, incident)


def lambda_handler(event, context):

    logger.info("Incident Triage Responder started...")

    records = event.get("Records", [])

    logger.info("Number of messages received: %s", len(records))

    batch_item_failures = []

    for record in records:
        message_id = record.get("messageId")

        try:
            process_incident(record, context)

        except Exception:
            logger.exception("Failed to process SQS message: %s", message_id)

            if message_id:
                batch_item_failures.append({"itemIdentifier": message_id})
            else:
                raise

    logger.info("Number of failed messages: %s", len(batch_item_failures))

    return {"batchItemFailures": batch_item_failures}
