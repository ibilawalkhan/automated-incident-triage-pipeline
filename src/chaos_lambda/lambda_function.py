import json
import logging

logger = logging.getLogger()
logger.setLevel(logging.INFO)


# The only event value that makes this function fail on purpose.
FAIL_EXCEPTION = "exception"


class ChaosError(RuntimeError):
    """A deliberate failure, used to trigger the alarm with real error logs."""


def simulate_exception():
    """Log a short, realistic error and raise.

    The text is fixed: nothing from the event or the environment is logged.
    """

    logger.info("Processing order batch...")
    logger.error(
        "Order processing failed: required setting PAYMENT_SERVICE_URL is missing"
    )

    raise ChaosError("Required setting PAYMENT_SERVICE_URL is missing")


def lambda_handler(event, context):

    logger.info("Incident Triage Pipeline")

    if isinstance(event, dict) and event.get("fail") == FAIL_EXCEPTION:
        simulate_exception()

    logger.info("Chaos Lambda executed successfully!!!")
    logger.info("Generating test activity for CloudWatch...")

    return {
        "statusCode": 200,
        "body": json.dumps(
            {
                "message": "Chaos Lambda executed successfully!!!",
                "project": "automated-incident-triage-pipeline",
            }
        ),
    }
