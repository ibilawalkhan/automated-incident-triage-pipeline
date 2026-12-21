import importlib.util
import json
import logging
from pathlib import Path

import pytest

module_path = (
    Path(__file__).resolve().parents[1] / "src" / "chaos_lambda" / "lambda_function.py"
)

spec = importlib.util.spec_from_file_location("chaos_lambda_under_test", module_path)

lambda_function = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lambda_function)


def test_chaos_lambda_returns_success():
    response = lambda_function.lambda_handler({}, None)

    assert response["statusCode"] == 200


def test_chaos_lambda_returns_valid_json():
    response = lambda_function.lambda_handler({}, None)

    body = json.loads(response["body"])

    assert isinstance(body, dict)


def test_chaos_lambda_returns_expected_message():
    response = lambda_function.lambda_handler({}, None)

    body = json.loads(response["body"])

    assert body["message"] == "Chaos Lambda executed successfully!!!"


def test_chaos_lambda_returns_expected_project():
    response = lambda_function.lambda_handler({}, None)

    body = json.loads(response["body"])

    assert body["project"] == "automated-incident-triage-pipeline"


# --- deliberate failure mode ---------------------------------------------------------


def test_a_fail_request_raises_the_chaos_error():
    with pytest.raises(lambda_function.ChaosError, match="PAYMENT_SERVICE_URL"):
        lambda_function.lambda_handler({"fail": "exception"}, None)


def test_the_failure_is_logged_as_an_error(caplog):
    with caplog.at_level(logging.INFO), pytest.raises(lambda_function.ChaosError):
        lambda_function.lambda_handler({"fail": "exception"}, None)

    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]

    assert errors == [
        "Order processing failed: required setting PAYMENT_SERVICE_URL is missing"
    ]
    assert "executed successfully" not in caplog.text


def test_nothing_from_the_event_is_logged(caplog):
    event = {"fail": "exception", "password": "placeholder-secret"}

    with caplog.at_level(logging.DEBUG), pytest.raises(lambda_function.ChaosError):
        lambda_function.lambda_handler(event, None)

    assert "placeholder-secret" not in caplog.text


@pytest.mark.parametrize(
    "event",
    [
        {},
        {"fail": False},
        {"fail": True},
        {"fail": ""},
        {"fail": "Exception"},
        {"fail": " exception "},
        {"fail": "timeout"},
        {"fail": ["exception"]},
        {"other": "exception"},
        None,
        "exception",
        ["fail"],
        5,
    ],
)
def test_it_only_fails_when_explicitly_asked(event):
    assert lambda_function.lambda_handler(event, None)["statusCode"] == 200
