import json
import logging

import httpx
import pytest
from pydantic import SecretStr

from responder_lambda.ai.schemas import Hypothesis, IncidentReport, Step
from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.context import IncidentContext
from responder_lambda.integrations.jira import (
    MAX_SUMMARY_LENGTH,
    JiraClient,
    JiraResult,
    build_jira_issue,
    incident_label,
)

BASE_URL = "https://example-site.atlassian.net"
TOKEN = "placeholder-jira-token"
SECRET = "hunter2"
KEY = "0123456789abcdef"


def make_context(**overrides):
    values = {
        "alarm_name": "orders-api-error-alarm",
        "region": "ap-southeast-2",
        "incident_key": KEY,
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


def fields(issue):
    return issue["fields"]


def adf_text(node):
    """Every piece of text in an ADF document."""
    if isinstance(node, dict):
        if node.get("type") == "text":
            return [node["text"]]
        return [t for child in node.get("content", []) for t in adf_text(child)]
    return []


# --- issue body -------------------------------------------------------------------


def test_issue_has_project_type_summary_and_labels():
    issue = build_jira_issue(make_report(), make_context(), project_key="INC")

    assert fields(issue)["project"] == {"key": "INC"}
    assert fields(issue)["issuetype"] == {"name": "Task"}
    assert fields(issue)["summary"] == "[P2] Incident: orders-api-error-alarm"
    assert fields(issue)["labels"] == [
        "incident-copilot",
        f"incident-key-{KEY}",
        "severity-p2",
    ]


def test_the_issue_type_can_be_chosen():
    issue = build_jira_issue(
        make_report(), make_context(), project_key="INC", issue_type="Bug"
    )

    assert fields(issue)["issuetype"] == {"name": "Bug"}


def test_description_is_valid_adf_with_the_required_content():
    description = fields(
        build_jira_issue(make_report(), make_context(), project_key="INC")
    )["description"]

    assert description["type"] == "doc"
    assert description["version"] == 1

    text = " ".join(adf_text(description))

    assert "The function raised the same error repeatedly." in text
    assert "Unhandled KeyError" in text
    assert "evidence: E5, E2" in text
    assert "[high risk] Deploy a fix" in text
    assert "Alarm: orders-api-error-alarm" in text
    assert "Incident key: " + KEY in text
    assert "Evidence limited: no" in text


def test_no_text_node_or_list_is_ever_empty():
    report = make_report(hypotheses=[], next_steps=[], evidence_limited=True)

    description = fields(build_jira_issue(report, make_context(), project_key="INC"))[
        "description"
    ]

    def check(node):
        if node.get("type") == "text":
            assert node["text"] != ""
        if node.get("type") in {"bulletList", "paragraph", "heading", "doc"}:
            assert node["content"]
        for child in node.get("content", []):
            check(child)

    check(description)

    text = " ".join(adf_text(description))

    assert "No probable cause could be identified" in text
    assert "No actions recommended" in text
    assert "Evidence limited: yes" in text


def test_the_issue_is_json_serialisable():
    json.dumps(build_jira_issue(make_report(), make_context(), project_key="INC"))


def test_a_fallback_ticket_says_so_in_title_description_and_reason():
    context = make_context(
        analysis_mode="fallback", error_code="ANALYSIS_FAILED:NOT_CONFIGURED"
    )

    issue = build_jira_issue(make_report(hypotheses=[]), context, project_key="INC")
    text = " ".join(adf_text(fields(issue)["description"]))

    assert "AI analysis unavailable" in fields(issue)["summary"]
    assert "AI analysis was unavailable" in text
    assert "Reason: ANALYSIS_FAILED:NOT_CONFIGURED" in text


def test_an_ai_ticket_has_no_fallback_wording():
    issue = build_jira_issue(make_report(), make_context(), project_key="INC")

    assert "unavailable" not in json.dumps(issue)


@pytest.mark.parametrize("severity", ["P1", "P2", "P3"])
def test_severity_appears_in_title_and_label(severity):
    issue = build_jira_issue(
        make_report(severity=severity), make_context(), project_key="INC"
    )

    assert fields(issue)["summary"].startswith(f"[{severity}]")
    assert f"severity-{severity.lower()}" in fields(issue)["labels"]


def test_secrets_in_report_text_are_redacted():
    report = make_report(
        summary=f"password={SECRET} was logged.",
        hypotheses=[
            Hypothesis(
                cause=f"token={SECRET}",
                category="code_error",
                confidence="low",
                evidence_ids=["E1"],
            )
        ],
        next_steps=[Step(action=f"api_key={SECRET}", risk="low")],
    )

    issue = build_jira_issue(report, make_context(), project_key="INC")

    assert SECRET not in json.dumps(issue)


def test_the_summary_is_a_single_line_within_jiras_limit():
    context = make_context(alarm_name="a\n" * 200)

    summary = fields(build_jira_issue(make_report(), context, project_key="INC"))[
        "summary"
    ]

    assert "\n" not in summary
    assert len(summary) <= MAX_SUMMARY_LENGTH


@pytest.mark.parametrize(
    "project_key", ["inc", "I", "INC OR 1=1", '"INC"', "", "TOOLONGKEY123"]
)
def test_an_invalid_project_key_is_refused(project_key):
    with pytest.raises(ValueError, match="project key"):
        build_jira_issue(make_report(), make_context(), project_key=project_key)


@pytest.mark.parametrize(
    "key", ['abc" OR project = "X', "a b", "", "x" * 200, "a\nb", "a'b", "key;drop"]
)
def test_an_unsafe_incident_key_is_refused_before_it_can_reach_a_query(key):
    with pytest.raises(ValueError, match="label"):
        incident_label(key)

    with pytest.raises(ValueError, match="label"):
        build_jira_issue(
            make_report(), make_context(incident_key=key), project_key="INC"
        )


# --- client: construction ---------------------------------------------------------


def make_client(handler, **overrides):
    values = {
        "base_url": BASE_URL,
        "email": "alerts@example.com",
        "api_token": SecretStr(TOKEN),
        "project_key": "INC",
        "http_client": httpx.Client(transport=httpx.MockTransport(handler)),
    }
    values.update(overrides)
    return JiraClient(**values)


@pytest.mark.parametrize(
    "url",
    [
        "http://example-site.atlassian.net",
        "https://user:pass@example-site.atlassian.net",
        "example-site.atlassian.net",
        "",
    ],
)
def test_an_unsafe_base_url_is_refused(url):
    with pytest.raises(IntegrationError) as error:
        make_client(lambda r: httpx.Response(200), base_url=url)

    assert error.value.code == "JIRA_INVALID_BASE_URL"


@pytest.mark.parametrize("project_key", ["inc", 'INC" OR 1=1 --', ""])
def test_the_client_refuses_an_unsafe_project_key(project_key):
    with pytest.raises(IntegrationError) as error:
        make_client(lambda r: httpx.Response(200), project_key=project_key)

    assert error.value.code == "JIRA_INVALID_PROJECT_KEY"


def test_the_base_url_path_is_dropped():
    captured = []

    def handler(request):
        captured.append(request)
        return httpx.Response(200, json={"issues": []})

    make_client(handler, base_url=BASE_URL + "/some/path/").find_existing_issue(KEY)

    assert str(captured[0].url).startswith(BASE_URL + "/rest/api/3/search/jql")


# --- client: searching ------------------------------------------------------------


def test_search_uses_the_enhanced_endpoint_with_a_label_query_and_basic_auth():
    captured = []

    def handler(request):
        captured.append(request)
        return httpx.Response(200, json={"issues": []})

    assert make_client(handler).find_existing_issue(KEY) is None

    request = captured[0]

    assert request.method == "GET"
    assert request.url.path == "/rest/api/3/search/jql"
    assert request.url.params["jql"] == (
        f'project = "INC" AND labels = "incident-key-{KEY}"'
    )
    assert request.url.params["maxResults"] == "1"
    assert request.url.params["fields"] == "key"
    assert request.headers["authorization"].startswith("Basic ")
    assert request.headers["accept"] == "application/json"


def test_search_returns_the_existing_issue_key():
    client = make_client(
        lambda r: httpx.Response(200, json={"issues": [{"key": "INC-42"}]})
    )

    assert client.find_existing_issue(KEY) == "INC-42"


@pytest.mark.parametrize(
    "body",
    [
        {"issues": "nope"},
        {},
        {"issues": [{"key": "not a key"}]},
        {"issues": [{"key": 5}]},
        {"issues": ["x"]},
        {"issues": [{}]},
        [],
    ],
)
def test_a_malformed_search_response_is_rejected(body):
    client = make_client(lambda r: httpx.Response(200, json=body))

    with pytest.raises(IntegrationError) as error:
        client.find_existing_issue(KEY)

    assert error.value.code == "JIRA_INVALID_RESPONSE"


def test_a_search_response_that_is_not_json_is_rejected():
    client = make_client(lambda r: httpx.Response(200, text="<html>"))

    with pytest.raises(IntegrationError, match="JIRA_INVALID_RESPONSE"):
        client.find_existing_issue(KEY)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 429, 500, 503])
def test_search_failures_give_fixed_status_codes(status):
    client = make_client(lambda r: httpx.Response(status, text=f"echo {SECRET}"))

    with pytest.raises(IntegrationError) as error:
        client.find_existing_issue(KEY)

    assert error.value.code == f"JIRA_HTTP_{status}"
    assert SECRET not in error.value.code


# --- client: creating -------------------------------------------------------------


def test_create_posts_the_payload_and_returns_the_key():
    captured = []

    def handler(request):
        captured.append(request)
        return httpx.Response(201, json={"id": "1", "key": "INC-7", "self": "x"})

    payload = {"fields": {"summary": "s"}}

    assert make_client(handler).create_issue(payload) == "INC-7"

    request = captured[0]

    assert request.method == "POST"
    assert request.url.path == "/rest/api/3/issue"
    assert json.loads(request.content) == payload
    assert request.headers["authorization"].startswith("Basic ")


@pytest.mark.parametrize("status", [200, 400, 401, 403, 404, 429, 500])
def test_only_201_counts_as_created(status):
    client = make_client(lambda r: httpx.Response(status, json={"key": "INC-1"}))

    with pytest.raises(IntegrationError) as error:
        client.create_issue({})

    assert error.value.code == f"JIRA_HTTP_{status}"


@pytest.mark.parametrize("body", [{}, {"key": "bad key"}, {"key": 5}, []])
def test_a_malformed_create_response_is_rejected(body):
    client = make_client(lambda r: httpx.Response(201, json=body))

    with pytest.raises(IntegrationError, match="JIRA_INVALID_RESPONSE"):
        client.create_issue({})


# --- client: duplicate protection -------------------------------------------------


def test_a_new_incident_creates_a_ticket():
    calls = []

    def handler(request):
        calls.append(request.method)

        if request.method == "GET":
            return httpx.Response(200, json={"issues": []})

        return httpx.Response(201, json={"key": "INC-9"})

    result = make_client(handler).create_incident_issue(make_report(), make_context())

    assert result == JiraResult("INC-9", created=True)
    assert calls == ["GET", "POST"]


def test_an_existing_ticket_is_reused_and_nothing_is_created():
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(200, json={"issues": [{"key": "INC-5"}]})

    result = make_client(handler).create_incident_issue(make_report(), make_context())

    assert result == JiraResult("INC-5", created=False)
    assert calls == ["GET"]


def test_processing_the_same_incident_twice_creates_one_ticket():
    tickets = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"issues": [{"key": k} for k in tickets]})

        tickets.append(f"INC-{len(tickets) + 1}")
        return httpx.Response(201, json={"key": tickets[-1]})

    client = make_client(handler)

    first = client.create_incident_issue(make_report(), make_context())
    second = client.create_incident_issue(make_report(), make_context())

    assert (first.created, second.created) == (True, False)
    assert first.issue_key == second.issue_key
    assert len(tickets) == 1


def test_a_failed_search_stops_creation_rather_than_risking_a_duplicate():
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(500)

    with pytest.raises(IntegrationError, match="JIRA_HTTP_500"):
        make_client(handler).create_incident_issue(make_report(), make_context())

    assert calls == ["GET"]


def test_the_created_ticket_carries_the_incident_label():
    posted = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"issues": []})

        posted.append(json.loads(request.content))
        return httpx.Response(201, json={"key": "INC-3"})

    make_client(handler).create_incident_issue(make_report(), make_context())

    assert incident_label(KEY) in posted[0]["fields"]["labels"]
    assert posted[0]["fields"]["project"] == {"key": "INC"}


def test_the_configured_issue_type_is_used():
    posted = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"issues": []})

        posted.append(json.loads(request.content))
        return httpx.Response(201, json={"key": "INC-3"})

    make_client(handler, issue_type="Bug").create_incident_issue(
        make_report(), make_context()
    )

    assert posted[0]["fields"]["issuetype"] == {"name": "Bug"}


# --- network failures and secrecy -------------------------------------------------


def test_timeouts_become_a_fixed_code():
    def handler(request):
        raise httpx.ReadTimeout("slow " + BASE_URL)

    with pytest.raises(IntegrationError) as error:
        make_client(handler).find_existing_issue(KEY)

    assert error.value.code == "JIRA_TIMEOUT"
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__ is True


def test_network_errors_become_a_fixed_code_without_the_message():
    def handler(request):
        raise httpx.ConnectError("could not reach " + BASE_URL)

    with pytest.raises(IntegrationError) as error:
        make_client(handler).create_issue({})

    assert error.value.code == "JIRA_NETWORK_ERROR:ConnectError"
    assert "atlassian" not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__ is True


def test_the_token_is_never_logged_or_shown(caplog):
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    client = make_client(lambda r: httpx.Response(200, json={"issues": []}))

    with caplog.at_level(logging.DEBUG):
        client.find_existing_issue(KEY)

    assert TOKEN not in caplog.text
    assert TOKEN not in repr(client._http)


def test_credentials_are_sent_only_in_the_authorization_header():
    captured = []

    def handler(request):
        captured.append(request)
        return httpx.Response(200, json={"issues": []})

    make_client(handler).find_existing_issue(KEY)

    request = captured[0]

    assert TOKEN not in str(request.url)
    assert TOKEN not in request.content.decode()


def test_empty_text_becomes_a_placeholder_because_jira_rejects_empty_nodes():
    from responder_lambda.integrations.jira.document import _text

    assert _text("")["text"] == "-"
    assert _text("abc")["text"] == "abc"
