import json
import logging

import httpx
import pytest
from pydantic import SecretStr

from responder_lambda.ai.schemas import Hypothesis, IncidentReport, Step
from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.context import IncidentContext
from responder_lambda.integrations.slack import (
    MAX_HEADER_LENGTH,
    MAX_SECTION_LENGTH,
    SEVERITY_ICONS,
    SlackClient,
    build_slack_message,
)

WEBHOOK = "https://hooks.slack.com/services/TPLACEHOLDER/BPLACEHOLDER/placeholder"
SECRET = "hunter2"


def make_context(**overrides):
    values = {
        "alarm_name": "orders-api-error-alarm",
        "region": "ap-southeast-2",
        "incident_key": "0123456789abcdef",
        "analysis_mode": "ai",
        "error_code": None,
    }
    values.update(overrides)
    return IncidentContext(**values)


def make_report(**overrides):
    values = {
        "severity": "P2",
        "summary": "The function raised the same error repeatedly.",
        "hypotheses": [
            Hypothesis(
                cause="Unhandled KeyError",
                category="code_error",
                confidence="high",
                evidence_ids=["E5", "E2"],
            )
        ],
        "next_steps": [
            Step(action="Inspect the handler code", risk="low"),
            Step(action="Deploy a fix", risk="high"),
        ],
        "evidence_limited": False,
    }
    values.update(overrides)
    return IncidentReport(**values)


def all_text(message):
    return json.dumps(message)


def section_texts(message):
    return [
        block["text"]["text"]
        for block in message["blocks"]
        if block["type"] == "section"
    ]


# --- message ----------------------------------------------------------------------


def test_message_has_a_header_with_severity_and_alarm():
    message = build_slack_message(make_report(), make_context())

    header = message["blocks"][0]

    assert header["type"] == "header"
    assert header["text"]["type"] == "plain_text"
    assert (
        header["text"]["text"] == f"{SEVERITY_ICONS['P2']} P2: orders-api-error-alarm"
    )


@pytest.mark.parametrize("severity", ["P1", "P2", "P3"])
def test_each_severity_has_its_own_icon(severity):
    message = build_slack_message(make_report(severity=severity), make_context())

    assert message["blocks"][0]["text"]["text"].startswith(SEVERITY_ICONS[severity])


def test_the_icons_are_distinct():
    assert len(set(SEVERITY_ICONS.values())) == 3


def test_message_includes_summary_causes_evidence_and_actions():
    message = build_slack_message(make_report(), make_context())
    text = all_text(message)

    assert "The function raised the same error repeatedly." in text
    assert "Unhandled KeyError" in text
    assert "code_error" in text
    assert "high" in text
    assert "evidence: E5, E2" in text
    assert "Inspect the handler code" in text
    assert "[high risk] Deploy a fix" in text


def test_message_has_fallback_notification_text():
    message = build_slack_message(make_report(), make_context())

    assert message["text"] == "P2 incident: orders-api-error-alarm"


def test_context_line_shows_region_mode_and_key():
    message = build_slack_message(make_report(), make_context())
    context_block = message["blocks"][-1]

    assert context_block["type"] == "context"

    text = context_block["elements"][0]["text"]

    assert "Region: ap-southeast-2" in text
    assert "Mode: ai" in text
    assert "Incident key: 0123456789abcdef" in text
    assert "Evidence was limited" not in text


def test_limited_evidence_is_flagged():
    message = build_slack_message(make_report(evidence_limited=True), make_context())

    assert "Evidence was limited" in message["blocks"][-1]["elements"][0]["text"]


def test_a_report_with_no_causes_or_actions_says_so():
    report = make_report(hypotheses=[], next_steps=[])

    text = all_text(build_slack_message(report, make_context()))

    assert "No probable cause could be identified" in text
    assert "No actions recommended" in text


def test_a_hypothesis_without_evidence_says_none():
    report = make_report(
        hypotheses=[
            Hypothesis(cause="x", category="unknown", confidence="low", evidence_ids=[])
        ]
    )

    assert "evidence: none" in all_text(build_slack_message(report, make_context()))


# --- fallback ---------------------------------------------------------------------


def test_a_fallback_report_carries_a_clear_warning_and_reason():
    context = make_context(
        analysis_mode="fallback", error_code="ANALYSIS_FAILED:NOT_CONFIGURED"
    )

    message = build_slack_message(make_report(hypotheses=[]), context)

    assert "AI analysis was unavailable" in section_texts(message)[0]
    assert "severity was not assessed" in section_texts(message)[0]
    assert (
        "Reason: ANALYSIS_FAILED:NOT_CONFIGURED"
        in message["blocks"][-1]["elements"][0]["text"]
    )


def test_an_ai_report_has_no_fallback_warning():
    text = all_text(build_slack_message(make_report(), make_context()))

    assert "AI analysis was unavailable" not in text


# --- hostile text -----------------------------------------------------------------

HOSTILE = (
    "<!channel> <!here> <@U012AB3CD> <https://evil.example|click> "
    f"password={SECRET} & more"
)


def hostile_report():
    return make_report(
        summary=HOSTILE,
        hypotheses=[
            Hypothesis(
                cause=HOSTILE,
                category="code_error",
                confidence="high",
                evidence_ids=["E1"],
            )
        ],
        next_steps=[Step(action=HOSTILE, risk="low")],
    )


def test_mentions_and_links_in_report_text_cannot_fire():
    message = build_slack_message(hostile_report(), make_context())

    for text in section_texts(message):
        assert "<!channel>" not in text
        assert "<!here>" not in text
        assert "<@" not in text
        assert "<https" not in text

    assert "&lt;!channel&gt;" in all_text(message).replace("\\u0026", "&")


def test_secrets_in_report_text_are_redacted():
    assert SECRET not in all_text(build_slack_message(hostile_report(), make_context()))


def test_a_hostile_alarm_name_cannot_fire_in_the_notification_text():
    context = make_context(alarm_name="<!channel> alarm")

    message = build_slack_message(make_report(), context)

    assert "<!channel>" not in message["text"]
    assert "&lt;!channel&gt;" in message["text"]


def test_the_header_is_length_limited():
    context = make_context(alarm_name="a" * 400)

    message = build_slack_message(make_report(), context)

    assert len(message["blocks"][0]["text"]["text"]) == MAX_HEADER_LENGTH
    assert MAX_HEADER_LENGTH <= 150


def test_no_section_exceeds_slacks_limit_even_in_the_worst_case():
    nasty = "<" * 5000
    report = make_report(
        summary=nasty,
        hypotheses=[
            Hypothesis(
                cause=nasty,
                category="code_error",
                confidence="high",
                evidence_ids=["E1"],
            )
            for _ in range(3)
        ],
        next_steps=[Step(action=nasty, risk="low") for _ in range(10)],
    )

    message = build_slack_message(report, make_context())

    for text in section_texts(message):
        assert len(text) <= MAX_SECTION_LENGTH
        assert "<" not in text


def test_a_cut_never_leaves_half_an_escape():
    report = make_report(
        next_steps=[Step(action="<" * 249, risk="low") for _ in range(20)]
    )

    text = section_texts(build_slack_message(report, make_context()))[-1]

    assert len(text) <= MAX_SECTION_LENGTH

    remainder = text.replace("&lt;", "").replace("&amp;", "").replace("&gt;", "")

    assert "&" not in remainder


def test_the_message_is_json_serialisable():
    json.dumps(build_slack_message(hostile_report(), make_context()))


# --- client -----------------------------------------------------------------------


def make_client(handler):
    return SlackClient(
        SecretStr(WEBHOOK),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def ok_handler(captured):
    def handler(request):
        captured.append(request)
        return httpx.Response(200, text="ok")

    return handler


def test_post_sends_json_to_the_webhook():
    captured = []

    make_client(ok_handler(captured)).post({"text": "hello", "blocks": []})

    request = captured[0]

    assert request.method == "POST"
    assert str(request.url) == WEBHOOK
    assert json.loads(request.content) == {"text": "hello", "blocks": []}
    assert request.headers["content-type"] == "application/json"


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.slack.com/services/x",
        "https://evil.example/services/x",
        "https://hooks.slack.com.evil.example/x",
        "https://user:pass@hooks.slack.com/x",
        "ftp://hooks.slack.com/x",
        "",
    ],
)
def test_an_unsafe_webhook_address_is_refused(url):
    with pytest.raises(IntegrationError) as error:
        SlackClient(SecretStr(url))

    assert error.value.code == "SLACK_INVALID_WEBHOOK"
    assert url not in str(error.value) or url == ""


@pytest.mark.parametrize(
    "status, body, code",
    [
        (400, "invalid_payload", "SLACK_HTTP_400:invalid_payload"),
        (403, "action_prohibited", "SLACK_HTTP_403:action_prohibited"),
        (404, "no_service", "SLACK_HTTP_404:no_service"),
        (404, "channel_not_found", "SLACK_HTTP_404:channel_not_found"),
        (429, "rate limited", "SLACK_HTTP_429"),
        (500, "oops", "SLACK_HTTP_500"),
        (302, "", "SLACK_HTTP_302"),
    ],
)
def test_http_failures_give_fixed_codes(status, body, code):
    client = make_client(lambda request: httpx.Response(status, text=body))

    with pytest.raises(IntegrationError) as error:
        client.post({"text": "x"})

    assert error.value.code == code


def test_unknown_error_bodies_are_never_copied_into_the_code():
    client = make_client(
        lambda request: httpx.Response(400, text=f"echo {SECRET} {WEBHOOK}")
    )

    with pytest.raises(IntegrationError) as error:
        client.post({"text": "x"})

    assert error.value.code == "SLACK_HTTP_400"


def test_a_200_response_that_is_not_ok_is_a_failure():
    client = make_client(lambda request: httpx.Response(200, text="<html>login</html>"))

    with pytest.raises(IntegrationError) as error:
        client.post({"text": "x"})

    assert error.value.code == "SLACK_UNEXPECTED_RESPONSE"


def test_ok_with_whitespace_is_accepted():
    make_client(lambda request: httpx.Response(200, text="ok\n")).post({"text": "x"})


def test_redirects_are_not_followed():
    followed = []

    def handler(request):
        if "evil" in str(request.url):
            followed.append(request)
            return httpx.Response(200, text="ok")

        return httpx.Response(302, headers={"location": "https://evil.example/x"})

    from responder_lambda.integrations.common.http import create_http_client

    client = SlackClient(SecretStr(WEBHOOK))
    client._http = create_http_client()
    client._http._transport = httpx.MockTransport(handler)

    with pytest.raises(IntegrationError, match="SLACK_HTTP_302"):
        client.post({"text": "x"})

    assert followed == []


def test_timeouts_become_a_fixed_code():
    def handler(request):
        raise httpx.ReadTimeout("timed out talking to " + WEBHOOK)

    with pytest.raises(IntegrationError) as error:
        make_client(handler).post({"text": "x"})

    assert error.value.code == "SLACK_TIMEOUT"
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__ is True


def test_network_errors_become_a_fixed_code_without_the_message():
    def handler(request):
        raise httpx.ConnectError("could not reach " + WEBHOOK)

    with pytest.raises(IntegrationError) as error:
        make_client(handler).post({"text": "x"})

    assert error.value.code == "SLACK_NETWORK_ERROR:ConnectError"
    assert "hooks.slack.com" not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__ is True


def test_the_webhook_url_is_never_logged(caplog):
    logging.getLogger("httpx").setLevel(logging.NOTSET)

    with caplog.at_level(logging.DEBUG):
        make_client(ok_handler([])).post({"text": "x"})

    assert "TPLACEHOLDER" not in caplog.text
    assert WEBHOOK not in caplog.text


def test_the_webhook_url_is_not_in_the_clients_repr():
    client = SlackClient(SecretStr(WEBHOOK))

    assert "TPLACEHOLDER" not in repr(client._webhook_url)
