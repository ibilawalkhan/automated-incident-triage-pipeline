import json
from pathlib import Path
from typing import NotRequired, TypedDict
from unittest.mock import Mock

import pytest
from langgraph.graph import END, START, StateGraph

from responder_lambda.ai.graph import (
    MAX_GRAPH_STEPS,
    analyze_alarm,
    build_graph,
    route_after_collection,
)
from responder_lambda.ai.provider import ProviderConfigurationError
from responder_lambda.ai.schemas import Hypothesis, IncidentReport
from responder_lambda.config import AIProviderConfig, EvidenceConfig

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "cloudwatch_alarm.json"

SECRET = "my-secret-password"


class FakeStructuredRunnable:
    def __init__(self, outcome, received_messages):
        self.outcome = outcome
        self.received_messages = received_messages

    def invoke(self, messages):
        self.received_messages.append(messages)

        if isinstance(self.outcome, Exception):
            raise self.outcome

        return self.outcome


class FakeChatModel:
    """Offline fake provider. It never performs a network request."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.received_messages = []

    def with_structured_output(self, _schema):
        return FakeStructuredRunnable(self.outcome, self.received_messages)

    @property
    def was_called(self) -> bool:
        return bool(self.received_messages)


def make_report(*evidence_ids):
    return IncidentReport(
        severity="P3",
        summary="Isolated Lambda failure.",
        hypotheses=[
            Hypothesis(
                cause="Unhandled exception",
                category="code_error",
                confidence="high",
                evidence_ids=list(evidence_ids),
            )
        ],
        next_steps=[],
        evidence_limited=False,
    )


def load_event(state_value="ALARM"):
    event = json.loads(FIXTURE.read_text(encoding="utf-8"))
    event["detail"]["state"]["value"] = state_value
    return event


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
                    {"Name": "FunctionName", "Value": "incident-triage-chaos-lambda"}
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
    cloudwatch.get_metric_data.return_value = {"MetricDataResults": []}
    logs.filter_log_events.return_value = {
        "events": [
            {"timestamp": 1794379715000, "message": "Simulated Lambda failure"},
            {"timestamp": 1794379717000, "message": f"password={SECRET}"},
        ]
    }

    return cloudwatch, logs


@pytest.fixture
def clients():
    return create_clients()


@pytest.fixture
def forbid_default_model(monkeypatch):
    """Fail the test if the graph tries to build a real provider model."""

    def forbidden(_config):
        raise AssertionError("The default model must not be created")

    monkeypatch.setattr("responder_lambda.ai.graph.get_chat_model", forbidden)


# --- Full workflow with the real collector and fake AWS clients --------------


def test_full_workflow_produces_a_validated_report(clients, forbid_default_model):
    cloudwatch, logs = clients
    model = FakeChatModel(make_report("E1"))

    state = analyze_alarm(
        load_event(),
        model=model,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["error"] is None
    assert state["incident_report"] == make_report("E1")
    assert state["validation_errors"] == []
    assert state["evidence_bundle"]["alarm_name"] == (
        "incident-triage-lambda-error-alarm"
    )


def test_invented_evidence_ids_are_removed_end_to_end(clients, forbid_default_model):
    cloudwatch, logs = clients
    model = FakeChatModel(make_report("E1", "E404"))

    state = analyze_alarm(
        load_event(),
        model=model,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["incident_report"].hypotheses[0].evidence_ids == ["E1"]
    assert state["validation_errors"] == ["HYPOTHESIS_1_INVALID_EVIDENCE_ID"]
    assert state["incident_report"].evidence_limited is True


def test_secrets_in_logs_never_reach_the_model(clients, forbid_default_model):
    cloudwatch, logs = clients
    model = FakeChatModel(make_report("E1"))

    analyze_alarm(
        load_event(),
        model=model,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    sent_text = " ".join(str(message.content) for message in model.received_messages[0])

    assert "Simulated Lambda failure" in sent_text
    assert SECRET not in sent_text


def test_event_is_not_mutated(clients, forbid_default_model):
    cloudwatch, logs = clients
    event = load_event()
    original = json.loads(json.dumps(event))

    analyze_alarm(
        event,
        model=FakeChatModel(make_report("E1")),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert event == original


# --- Dependency injection ----------------------------------------------------


@pytest.mark.filterwarnings("error::UserWarning")
def test_evidence_config_and_clients_reach_the_collector_intact(monkeypatch):
    """LangGraph treats a node parameter named 'config' as its run config.

    Binding our EvidenceConfig through that name (for example with
    functools.partial) makes LangGraph emit a UserWarning, and it overwrites
    the value if the parameter is unannotated. The graph uses closures to stay
    clear of this. UserWarnings are errors here, so that regression fails.
    """

    captured = {}

    def spy(**kwargs):
        captured.update(kwargs)
        return {"ignored": True, "reason": "test"}

    monkeypatch.setattr("responder_lambda.ai.nodes.collect_evidence", spy)

    config = EvidenceConfig()
    event = load_event()

    analyze_alarm(
        event,
        model=FakeChatModel(make_report("E1")),
        cloudwatch_client="CLOUDWATCH",
        logs_client="LOGS",
        evidence_config=config,
    )

    assert captured["config"] is config
    assert captured["cloudwatch_client"] == "CLOUDWATCH"
    assert captured["logs_client"] == "LOGS"
    assert captured["event"] == event


def test_two_runs_are_independent(clients, forbid_default_model):
    cloudwatch, logs = clients

    first = analyze_alarm(
        load_event(),
        model=FakeChatModel(make_report("E1")),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )
    second = analyze_alarm(
        load_event(),
        model=FakeChatModel(RuntimeError("provider down")),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert first["incident_report"] is not None
    assert first["error"] is None
    assert second["incident_report"] is None
    assert second["error"] == "ANALYSIS_FAILED:RuntimeError"


# --- Recovery events ---------------------------------------------------------


def test_recovery_event_ends_early_without_calling_aws_or_the_model(
    clients,
    forbid_default_model,
):
    cloudwatch, logs = clients
    model = FakeChatModel(make_report("E1"))

    state = analyze_alarm(
        load_event("OK"),
        model=model,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["evidence_bundle"]["ignored"] is True
    assert state["incident_report"] is None
    assert not model.was_called
    cloudwatch.describe_alarms.assert_not_called()
    logs.filter_log_events.assert_not_called()


def test_recovery_event_needs_no_api_key(monkeypatch, clients):
    def no_key(_config):
        raise ProviderConfigurationError("OPENAI_API_KEY is required")

    monkeypatch.setattr("responder_lambda.ai.graph.get_chat_model", no_key)
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event("OK"),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["evidence_bundle"]["ignored"] is True


# --- Lazy default model ------------------------------------------------------


def test_default_model_is_created_once_for_a_real_incident(monkeypatch, clients):
    created_with = []
    model = FakeChatModel(make_report("E1"))

    def fake_get_chat_model(config):
        created_with.append(config)
        return model

    monkeypatch.setattr("responder_lambda.ai.graph.get_chat_model", fake_get_chat_model)
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert len(created_with) == 1
    assert isinstance(created_with[0], AIProviderConfig)
    assert state["incident_report"] is not None
    assert model.was_called


def test_missing_api_key_surfaces_for_a_real_incident(monkeypatch, clients):
    def no_key(_config):
        raise ProviderConfigurationError("OPENAI_API_KEY is required")

    monkeypatch.setattr("responder_lambda.ai.graph.get_chat_model", no_key)
    cloudwatch, logs = clients

    with pytest.raises(ProviderConfigurationError):
        analyze_alarm(
            load_event(),
            cloudwatch_client=cloudwatch,
            logs_client=logs,
            evidence_config=EvidenceConfig(),
        )


# --- Failure handling --------------------------------------------------------


def test_analysis_failure_is_reported_in_state(clients, forbid_default_model):
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        model=FakeChatModel(RuntimeError(f"provider echoed {SECRET}")),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["incident_report"] is None
    assert state["error"] == "ANALYSIS_FAILED:RuntimeError"
    assert SECRET not in str(state["error"])


def test_invalid_model_output_is_reported_in_state(clients, forbid_default_model):
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        model=FakeChatModel({"severity": "P9"}),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["incident_report"] is None
    assert state["error"] == "ANALYSIS_FAILED:ValidationError"


def test_evidence_collection_failure_propagates(clients, forbid_default_model):
    cloudwatch, logs = clients
    cloudwatch.describe_alarms.side_effect = RuntimeError("AWS unavailable")

    with pytest.raises(RuntimeError, match="AWS unavailable"):
        analyze_alarm(
            load_event(),
            model=FakeChatModel(make_report("E1")),
            cloudwatch_client=cloudwatch,
            logs_client=logs,
            evidence_config=EvidenceConfig(),
        )


def test_invalid_event_propagates(clients, forbid_default_model):
    cloudwatch, logs = clients
    event = load_event()
    event["source"] = "unexpected.source"

    with pytest.raises(ValueError, match="Unexpected event source"):
        analyze_alarm(
            event,
            model=FakeChatModel(make_report("E1")),
            cloudwatch_client=cloudwatch,
            logs_client=logs,
            evidence_config=EvidenceConfig(),
        )


# --- Routing and structure ---------------------------------------------------


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ({"event": {}, "evidence_bundle": {"ignored": True}}, "end"),
        ({"event": {}, "evidence_bundle": {"ignored": False}}, "analyze"),
        ({"event": {}, "evidence_bundle": {}}, "analyze"),
        ({"event": {}, "evidence_bundle": None}, "analyze"),
        ({"event": {}}, "analyze"),
    ],
)
def test_routing_after_collection(state, expected):
    assert route_after_collection(state) == expected


def test_graph_structure():
    graph = build_graph(model=FakeChatModel(make_report("E1"))).get_graph()

    assert set(graph.nodes) == {
        "__start__",
        "collect_evidence",
        "analyze",
        "validate",
        "__end__",
    }
    assert {(edge.source, edge.target) for edge in graph.edges} == {
        ("__start__", "collect_evidence"),
        ("collect_evidence", "analyze"),
        ("collect_evidence", "__end__"),
        ("analyze", "validate"),
        ("validate", "__end__"),
    }


# --- Loop guard and framework behaviour we rely on ---------------------------


def test_recursion_limit_is_set_on_every_run(monkeypatch):
    captured = {}

    class SpyGraph:
        def invoke(self, state_input, config=None):
            captured["input"] = state_input
            captured["config"] = config
            return {"event": state_input["event"]}

    monkeypatch.setattr("responder_lambda.ai.graph.build_graph", lambda **_: SpyGraph())

    analyze_alarm({"any": "event"})

    assert captured["input"] == {"event": {"any": "event"}}
    assert captured["config"] == {"recursion_limit": MAX_GRAPH_STEPS}
    assert 3 < MAX_GRAPH_STEPS <= 10


def test_langgraph_accepts_nodes_that_return_an_empty_update():
    """Our nodes return {} to skip. This pins that LangGraph version behaviour."""

    class State(TypedDict):
        value: NotRequired[str]

    def returns_empty(_state):
        return {}

    def returns_none(_state):
        return None

    def sets_value(_state):
        return {"value": "set"}

    graph = StateGraph(State)
    graph.add_node("empty", returns_empty)
    graph.add_node("none", returns_none)
    graph.add_node("set", sets_value)
    graph.add_edge(START, "empty")
    graph.add_edge("empty", "none")
    graph.add_edge("none", "set")
    graph.add_edge("set", END)

    assert graph.compile().invoke({}) == {"value": "set"}
