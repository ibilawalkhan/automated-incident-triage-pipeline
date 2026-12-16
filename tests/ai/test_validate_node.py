import copy
import logging

import pytest

from responder_lambda.ai.nodes import analyze_node, validate_node
from responder_lambda.ai.schemas import Hypothesis, IncidentReport

HOSTILE_ID = "E9; password=hunter2"


class FakeStructuredRunnable:
    def __init__(self, outcome):
        self.outcome = outcome

    def invoke(self, _messages, **_kwargs):
        if isinstance(self.outcome, Exception):
            raise self.outcome

        return self.outcome


class FakeChatModel:
    """Offline fake provider. It never performs a network request."""

    def __init__(self, outcome):
        self.outcome = outcome

    def with_structured_output(self, _schema):
        return FakeStructuredRunnable(self.outcome)


def make_report(*evidence_id_lists, evidence_limited=False):
    return IncidentReport(
        severity="P3",
        summary="Isolated Lambda failure.",
        hypotheses=[
            Hypothesis(
                cause=f"cause {index}",
                category="code_error",
                confidence="high",
                evidence_ids=ids,
            )
            for index, ids in enumerate(evidence_id_lists, start=1)
        ],
        next_steps=[],
        evidence_limited=evidence_limited,
    )


@pytest.fixture
def bundle():
    return {
        "ignored": False,
        "evidence_limited": False,
        "evidence": [
            {"evidence_id": "E1", "type": "alarm_configuration"},
            {"evidence_id": "E2", "type": "metric"},
        ],
    }


def make_state(bundle, report, **extra):
    return {"event": {}, "evidence_bundle": bundle, "incident_report": report, **extra}


# --- Nothing to validate -----------------------------------------------------


def test_returns_nothing_when_state_has_no_report_key(bundle):
    assert validate_node({"event": {}, "evidence_bundle": bundle}) == {}


def test_returns_nothing_when_report_is_none(bundle):
    assert validate_node(make_state(bundle, None)) == {}


def test_validator_is_not_called_without_a_report(bundle, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "responder_lambda.ai.nodes.validate_report",
        lambda *args, **kwargs: calls.append(args),
    )

    validate_node(make_state(bundle, None))

    assert calls == []


def test_earlier_error_is_not_masked_when_there_is_no_report(bundle):
    state = make_state(bundle, None, error="ANALYSIS_FAILED:RuntimeError")

    assert validate_node(state) == {}


# --- Valid and invalid reports -----------------------------------------------


def test_valid_report_passes_through_unchanged(bundle):
    report = make_report(["E1", "E2"])

    result = validate_node(make_state(bundle, report))

    assert result == {"incident_report": report, "validation_errors": []}


def test_success_does_not_touch_the_error_field(bundle):
    result = validate_node(make_state(bundle, make_report(["E1"])))

    assert "error" not in result


def test_nonexistent_evidence_ids_are_removed(bundle):
    result = validate_node(make_state(bundle, make_report(["E1", "E9"])))

    assert result["incident_report"].hypotheses[0].evidence_ids == ["E1"]
    assert result["validation_errors"] == ["HYPOTHESIS_1_INVALID_EVIDENCE_ID"]
    assert result["incident_report"].evidence_limited is True


def test_unsupported_hypotheses_are_dropped_and_rank_is_kept(bundle):
    report = make_report(["E2"], ["E8"], ["E1"])

    result = validate_node(make_state(bundle, report))

    causes = [item.cause for item in result["incident_report"].hypotheses]

    assert causes == ["cause 1", "cause 3"]
    assert result["validation_errors"] == [
        "HYPOTHESIS_2_INVALID_EVIDENCE_ID",
        "HYPOTHESIS_2_REMOVED",
    ]


def test_new_findings_are_appended_after_earlier_ones(bundle):
    state = make_state(
        bundle,
        make_report(["E9"]),
        validation_errors=["EARLIER_FINDING"],
    )

    result = validate_node(state)

    assert result["validation_errors"] == [
        "EARLIER_FINDING",
        "HYPOTHESIS_1_INVALID_EVIDENCE_ID",
        "HYPOTHESIS_1_REMOVED",
    ]


def test_earlier_findings_are_kept_when_nothing_new_is_found(bundle):
    state = make_state(
        bundle,
        make_report(["E1"]),
        validation_errors=["EARLIER_FINDING"],
    )

    assert validate_node(state)["validation_errors"] == ["EARLIER_FINDING"]


@pytest.mark.parametrize("missing_bundle", [None, {}])
def test_missing_evidence_means_nothing_is_trusted(missing_bundle):
    state = make_state(missing_bundle, make_report(["E1"]))

    result = validate_node(state)

    assert result["incident_report"].hypotheses == []
    assert result["incident_report"].evidence_limited is True
    assert "HYPOTHESIS_1_REMOVED" in result["validation_errors"]


def test_state_is_not_mutated(bundle):
    state = make_state(
        bundle,
        make_report(["E1", "E9"], []),
        validation_errors=["EARLIER_FINDING"],
    )
    before = copy.deepcopy(state)

    validate_node(state)

    assert state == before


# --- Fail closed -------------------------------------------------------------


def test_validator_failure_discards_the_report(bundle, monkeypatch):
    def broken_validator(*_args, **_kwargs):
        raise RuntimeError(f"internal detail {HOSTILE_ID}")

    monkeypatch.setattr("responder_lambda.ai.nodes.validate_report", broken_validator)

    result = validate_node(make_state(bundle, make_report(["E1"])))

    assert result == {
        "incident_report": None,
        "error": "VALIDATION_FAILED:RuntimeError",
    }


def test_validator_failure_does_not_leak_exception_text(bundle, monkeypatch, caplog):
    def broken_validator(*_args, **_kwargs):
        raise RuntimeError(f"internal detail {HOSTILE_ID}")

    monkeypatch.setattr("responder_lambda.ai.nodes.validate_report", broken_validator)

    with caplog.at_level(logging.INFO, logger="responder_lambda.ai.nodes"):
        result = validate_node(make_state(bundle, make_report(["E1"])))

    assert "hunter2" not in str(result)
    assert "hunter2" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_model_supplied_ids_do_not_reach_logs_or_findings(bundle, caplog):
    report = make_report([HOSTILE_ID])

    with caplog.at_level(logging.INFO, logger="responder_lambda.ai.nodes"):
        result = validate_node(make_state(bundle, report))

    assert "hunter2" not in caplog.text
    assert "hunter2" not in str(result["validation_errors"])
    assert "completed with 2 findings" in caplog.text


# --- analyze_node followed by validate_node ----------------------------------


def run_pipeline(bundle, model_outcome):
    state = {"event": {}, "evidence_bundle": bundle}
    state.update(analyze_node(state, model=FakeChatModel(model_outcome)))
    state.update(validate_node(state))
    return state


def test_pipeline_removes_citations_the_model_invented(bundle):
    state = run_pipeline(bundle, make_report(["E1", "E404"]))

    assert state["error"] is None
    assert state["incident_report"].hypotheses[0].evidence_ids == ["E1"]
    assert state["validation_errors"] == ["HYPOTHESIS_1_INVALID_EVIDENCE_ID"]
    assert state["incident_report"].evidence_limited is True


def test_pipeline_keeps_a_fully_grounded_report(bundle):
    report = make_report(["E1"], ["E2"])

    state = run_pipeline(bundle, report)

    assert state["incident_report"] == report
    assert state["validation_errors"] == []


def test_pipeline_does_not_mask_an_analysis_failure(bundle):
    state = run_pipeline(bundle, RuntimeError("provider down"))

    assert state["incident_report"] is None
    assert state["error"] == "ANALYSIS_FAILED:PERMANENT:RuntimeError"
    assert "validation_errors" not in state


def test_pipeline_ignores_recovery_events():
    state = run_pipeline({"ignored": True}, make_report(["E1"]))

    assert "incident_report" not in state
    assert "error" not in state
