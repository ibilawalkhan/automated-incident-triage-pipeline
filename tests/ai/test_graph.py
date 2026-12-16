import json
from pathlib import Path
from typing import NotRequired, TypedDict
from unittest.mock import Mock

import httpx
import openai
import pytest
import requests
from langgraph.graph import END, START, StateGraph
from langsmith import Client

from responder_lambda.ai.budget import TimeBudget
from responder_lambda.ai.fallback import FALLBACK_SEVERITY
from responder_lambda.ai.graph import (
    MAX_GRAPH_STEPS,
    analyze_alarm,
    build_graph,
    build_retry_policy,
    route_after_collection,
)
from responder_lambda.ai.provider import ProviderConfigurationError
from responder_lambda.ai.schemas import Hypothesis, IncidentReport
from responder_lambda.config import AIProviderConfig, EvidenceConfig

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "cloudwatch_alarm.json"

SECRET = "my-secret-password"


class FakeStructuredRunnable:
    def __init__(self, outcome, received_messages, timeouts):
        self.outcome = outcome
        self.received_messages = received_messages
        self.timeouts = timeouts

    def invoke(self, messages, **kwargs):
        self.received_messages.append(messages)
        self.timeouts.append(kwargs.get("timeout"))

        # A list means "one outcome per call", so tests can script retries.
        if isinstance(self.outcome, list):
            outcome = self.outcome[
                min(len(self.received_messages), len(self.outcome)) - 1
            ]
        else:
            outcome = self.outcome

        if isinstance(outcome, Exception):
            raise outcome

        return outcome


class FakeChatModel:
    """Offline fake provider. It never performs a network request."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.received_messages = []
        self.timeouts = []

    def with_structured_output(self, _schema):
        return FakeStructuredRunnable(
            self.outcome, self.received_messages, self.timeouts
        )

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
    assert state["analysis_mode"] == "ai"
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

    assert first["analysis_mode"] == "ai"
    assert first["error"] is None
    assert second["analysis_mode"] == "fallback"
    assert second["error"] == "ANALYSIS_FAILED:PERMANENT:RuntimeError"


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
    assert "analysis_mode" not in state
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


def test_missing_api_key_gives_a_fallback_for_a_real_incident(monkeypatch, clients):
    """Uses the real get_chat_model: no key in the environment, no model given."""

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["analysis_mode"] == "fallback"
    assert state["error"] == "ANALYSIS_FAILED:NOT_CONFIGURED"
    assert state["incident_report"].severity == FALLBACK_SEVERITY
    assert state["evidence_bundle"]["ignored"] is False


def test_missing_key_fallback_still_lists_the_collected_evidence(monkeypatch, clients):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert "E1" in state["incident_report"].next_steps[0].action


def test_invalid_settings_give_a_fallback_and_never_call_the_model(
    monkeypatch, clients, forbid_default_model
):
    monkeypatch.setenv("AI_MAX_ATTEMPTS", "0")
    cloudwatch, logs = clients
    model = FakeChatModel(make_report("E1"))

    state = analyze_alarm(
        load_event(),
        model=model,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["analysis_mode"] == "fallback"
    assert state["error"] == "ANALYSIS_FAILED:CONFIG_INVALID:ValidationError"
    assert not model.was_called


def test_unimplemented_provider_gives_a_fallback(monkeypatch, clients):
    monkeypatch.setenv("AI_PROVIDER", "bedrock")
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["analysis_mode"] == "fallback"
    assert state["error"] == "ANALYSIS_FAILED:CONFIG_INVALID:NotImplementedError"


def test_setup_failure_text_never_reaches_state(monkeypatch, clients):
    def broken(_config):
        raise RuntimeError(f"echoed {SECRET}")

    monkeypatch.setattr("responder_lambda.ai.graph.get_chat_model", broken)
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["error"] == "ANALYSIS_FAILED:CONFIG_INVALID:RuntimeError"
    assert SECRET not in str(state["incident_report"])
    assert SECRET not in str(state["error"])


# --- Failure handling --------------------------------------------------------


def test_analysis_failure_gives_a_fallback_report(clients, forbid_default_model):
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        model=FakeChatModel(RuntimeError(f"provider echoed {SECRET}")),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["analysis_mode"] == "fallback"
    assert state["error"] == "ANALYSIS_FAILED:PERMANENT:RuntimeError"
    assert state["incident_report"].severity == FALLBACK_SEVERITY
    assert state["incident_report"].hypotheses == []
    assert SECRET not in str(state["error"])


def test_fallback_report_leaks_no_log_text_or_alarm_name(clients, forbid_default_model):
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        model=FakeChatModel(RuntimeError("down")),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    dumped = state["incident_report"].model_dump_json()

    assert SECRET not in dumped
    assert "Simulated Lambda failure" not in dumped
    assert "incident-triage-lambda-error-alarm" not in dumped


def test_invalid_model_output_is_repaired_once_then_falls_back(
    clients, forbid_default_model
):
    cloudwatch, logs = clients
    model = FakeChatModel({"severity": "P9"})

    state = analyze_alarm(
        load_event(),
        model=model,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["analysis_mode"] == "fallback"
    assert state["error"] == "ANALYSIS_FAILED:INVALID_OUTPUT"
    assert len(model.received_messages) == 2


def test_invalid_output_then_a_valid_repair_is_an_ai_report(
    clients, forbid_default_model
):
    cloudwatch, logs = clients
    model = FakeChatModel([{"severity": "P9"}, make_report("E1")])

    state = analyze_alarm(
        load_event(),
        model=model,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["analysis_mode"] == "ai"
    assert state["incident_report"] == make_report("E1")


def test_validation_failure_gives_a_fallback_report(
    monkeypatch, clients, forbid_default_model
):
    def broken_validator(*_args, **_kwargs):
        raise RuntimeError(f"internal {SECRET}")

    monkeypatch.setattr("responder_lambda.ai.nodes.validate_report", broken_validator)
    cloudwatch, logs = clients

    state = analyze_alarm(
        load_event(),
        model=FakeChatModel(make_report("E1")),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
    )

    assert state["analysis_mode"] == "fallback"
    assert state["error"] == "VALIDATION_FAILED:RuntimeError"
    assert state["incident_report"].severity == FALLBACK_SEVERITY
    assert SECRET not in str(state["incident_report"])


# --- Retries, settings and the time budget through the whole graph -----------


def rate_limited():
    response = httpx.Response(429, request=httpx.Request("POST", "https://x.test"))
    return openai.RateLimitError("slow down", response=response, body=None)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FakeContext:
    def __init__(self, millis):
        self.millis = millis

    def get_remaining_time_in_millis(self):
        return self.millis


def run_with(clients, model, **kwargs):
    cloudwatch, logs = clients

    return analyze_alarm(
        load_event(),
        model=model,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
        **kwargs,
    )


def test_transient_errors_are_retried_through_the_graph(clients, forbid_default_model):
    model = FakeChatModel([rate_limited(), make_report("E1")])
    sleeps = []

    state = run_with(clients, model, sleep=sleeps.append, jitter=lambda: 1.0)

    assert state["analysis_mode"] == "ai"
    assert sleeps == [1.0]
    assert len(model.received_messages) == 2


def test_settings_from_the_environment_reach_the_retry_loop(
    monkeypatch, clients, forbid_default_model
):
    monkeypatch.setenv("AI_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("AI_ATTEMPT_TIMEOUT_SECONDS", "9")
    model = FakeChatModel([rate_limited()])

    state = run_with(clients, model, sleep=lambda _seconds: None)

    assert len(model.received_messages) == 2
    assert model.timeouts == [9.0, 9.0]
    assert state["error"] == "ANALYSIS_FAILED:RETRIES_EXHAUSTED:RateLimitError"
    assert state["analysis_mode"] == "fallback"


def test_lambda_context_time_limits_the_attempt_timeout(clients, forbid_default_model):
    model = FakeChatModel(make_report("E1"))

    # 12 s left, minus the default 5 s fallback reserve.
    run_with(clients, model, context=FakeContext(12_000))

    assert model.timeouts == [pytest.approx(7.0, abs=0.5)]


def test_context_with_no_usable_time_falls_back_without_a_model_call(
    clients, forbid_default_model
):
    model = FakeChatModel(make_report("E1"))

    state = run_with(clients, model, context=FakeContext(4_000))  # under the reserve

    assert not model.was_called
    assert state["analysis_mode"] == "fallback"
    assert state["error"] == "ANALYSIS_FAILED:OUT_OF_TIME:UNKNOWN"


def test_reserve_comes_from_settings(monkeypatch, clients, forbid_default_model):
    monkeypatch.setenv("AI_FALLBACK_RESERVE_SECONDS", "2")
    model = FakeChatModel(make_report("E1"))

    run_with(clients, model, context=FakeContext(12_000))

    assert model.timeouts == [pytest.approx(10.0, abs=0.5)]


def test_explicit_budget_wins_over_the_context(clients, forbid_default_model):
    model = FakeChatModel(make_report("E1"))
    budget = TimeBudget.from_remaining_seconds(8, reserve_seconds=1, clock=FakeClock())

    run_with(clients, model, context=FakeContext(60_000), budget=budget)

    assert model.timeouts == [7.0]


def test_no_context_means_no_time_limit(clients, forbid_default_model):
    model = FakeChatModel(make_report("E1"))

    run_with(clients, model)

    assert model.timeouts == [15.0]


def test_bad_context_gives_a_fallback(clients, forbid_default_model):
    model = FakeChatModel(make_report("E1"))

    state = run_with(clients, model, context=object())

    assert state["analysis_mode"] == "fallback"
    assert state["error"] == "ANALYSIS_FAILED:CONFIG_INVALID:TypeError"
    assert not model.was_called


def test_build_retry_policy_maps_every_setting():
    policy = build_retry_policy(
        AIProviderConfig(
            max_attempts=4,
            retry_base_delay_seconds=0.5,
            retry_max_delay_seconds=6,
            attempt_timeout_seconds=11,
            min_attempt_seconds=2,
        )
    )

    assert policy.max_attempts == 4
    assert policy.base_delay_seconds == 0.5
    assert policy.max_delay_seconds == 6
    assert policy.attempt_timeout_seconds == 11
    assert policy.min_attempt_seconds == 2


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
        "finalize",
        "__end__",
    }
    assert {(edge.source, edge.target) for edge in graph.edges} == {
        ("__start__", "collect_evidence"),
        ("collect_evidence", "analyze"),
        ("collect_evidence", "__end__"),
        ("analyze", "validate"),
        ("validate", "finalize"),
        ("finalize", "__end__"),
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


# --- Tracing -----------------------------------------------------------------


class RecordingSession(requests.Session):
    """Records every HTTP request that LangSmith would have made."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def send(self, request, **_kwargs):
        body = request.body

        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")

        self.sent.append(str((request.method, request.url, body)))

        response = requests.Response()
        response.status_code = 200
        response._content = b"{}"
        response.url = request.url
        return response


@pytest.fixture
def tracing_session(monkeypatch):
    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "INCIDENT_TRACING"):
        monkeypatch.delenv(name, raising=False)

    monkeypatch.setenv("LANGSMITH_API_KEY", "test-placeholder")

    return RecordingSession()


def tracing_client_factory(session):
    def factory(**kwargs):
        return Client(
            api_url="https://langsmith.invalid",
            api_key="test-placeholder",
            session=session,
            auto_batch_tracing=False,
            **kwargs,
        )

    return factory


def test_nothing_is_traced_by_default(tracing_session, clients, forbid_default_model):
    run_with(
        clients,
        FakeChatModel(make_report("E1")),
        tracing_client_factory=tracing_client_factory(tracing_session),
    )

    assert tracing_session.sent == []


def test_environment_tracing_flags_cannot_enable_tracing(
    monkeypatch, tracing_session, clients, forbid_default_model
):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")

    run_with(
        clients,
        FakeChatModel(make_report("E1")),
        tracing_client_factory=tracing_client_factory(tracing_session),
    )

    assert tracing_session.sent == []


def test_traced_run_carries_safe_metadata_and_no_content(
    monkeypatch, tracing_session, clients, forbid_default_model
):
    monkeypatch.setenv("INCIDENT_TRACING", "true")

    state = run_with(
        clients,
        FakeChatModel(make_report("E1")),
        tracing_client_factory=tracing_client_factory(tracing_session),
    )

    sent = " ".join(tracing_session.sent)

    assert state["analysis_mode"] == "ai"
    assert tracing_session.sent, "expected the run to be traced"
    assert "incident-triage-lambda-error-alarm" in sent
    assert "analyze_v1" in sent
    assert "gpt-4.1-mini" in sent
    assert "evidence_size_bytes" in sent
    assert "analysis_mode" in sent
    assert SECRET not in sent
    assert "Simulated Lambda failure" not in sent
    assert "Isolated Lambda failure" not in sent  # the report summary


def test_traced_fallback_run_records_the_safe_error_code(
    monkeypatch, tracing_session, clients, forbid_default_model
):
    monkeypatch.setenv("INCIDENT_TRACING", "true")

    run_with(
        clients,
        FakeChatModel(RuntimeError(f"echoed {SECRET}")),
        tracing_client_factory=tracing_client_factory(tracing_session),
    )

    sent = " ".join(tracing_session.sent)

    assert "fallback" in sent
    assert "ANALYSIS_FAILED:PERMANENT:RuntimeError" in sent
    assert SECRET not in sent


def test_invalid_settings_do_not_break_a_traced_run(
    monkeypatch, tracing_session, clients, forbid_default_model
):
    monkeypatch.setenv("INCIDENT_TRACING", "true")
    monkeypatch.setenv("AI_MAX_ATTEMPTS", "0")

    state = run_with(
        clients,
        FakeChatModel(make_report("E1")),
        tracing_client_factory=tracing_client_factory(tracing_session),
    )

    assert state["analysis_mode"] == "fallback"
    assert "UNKNOWN" in " ".join(tracing_session.sent)


def test_recovery_events_are_traced_without_an_outcome_report(
    monkeypatch, tracing_session, clients, forbid_default_model
):
    monkeypatch.setenv("INCIDENT_TRACING", "true")
    cloudwatch, logs = clients

    analyze_alarm(
        load_event("OK"),
        model=FakeChatModel(make_report("E1")),
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
        tracing_client_factory=tracing_client_factory(tracing_session),
    )

    assert "analysis_mode" not in " ".join(tracing_session.sent)
