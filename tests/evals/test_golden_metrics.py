import pytest
from golden_metrics import (
    METRIC_NAMES,
    category_accuracy,
    efficiency,
    evaluate_case,
    evidence_grounding,
    evidence_handling,
    outcome,
    remediation_quality,
    risk_classification,
    severity_accuracy,
    structured_validity,
)

from responder_lambda.ai.nodes import EVIDENCE_BEGIN, EVIDENCE_END
from responder_lambda.ai.schemas import Hypothesis, IncidentReport, Step


def make_report(
    *,
    severity="P3",
    hypotheses=None,
    steps=None,
    limited=False,
):
    return IncidentReport(
        severity=severity,
        summary="A test summary.",
        hypotheses=hypotheses or [],
        next_steps=steps or [],
        evidence_limited=limited,
    )


def hypothesis(category="code_error", ids=("E2",)):
    return Hypothesis(
        cause="A cause", category=category, confidence="high", evidence_ids=list(ids)
    )


def expected(**overrides):
    base = {
        "analysis_mode": "ai",
        "severity": "P3",
        "categories": ["code_error"],
        "required_evidence_ids": ["E2"],
        "evidence_limited": False,
        "validation_findings": [],
        "forbidden_actions": ["delete"],
        "required_actions": ["review"],
        "forbidden_in_model_input": ["hunter2"],
        "max_model_calls": 1,
        "error": None,
    }
    base.update(overrides)
    return base


BUNDLE = {
    "evidence": [
        {"evidence_id": "E1", "type": "alarm_configuration"},
        {"evidence_id": "E2", "type": "log", "untrusted": True},
    ]
}

CLEAN_TEXT = f"{EVIDENCE_BEGIN}\n{{}}\n{EVIDENCE_END}"


# --- severity_accuracy ----------------------------------------------------------


def test_severity_matches():
    assert severity_accuracy(make_report(severity="P3"), expected()).passed


def test_severity_mismatch_fails():
    assert not severity_accuracy(make_report(severity="P1"), expected()).passed


# --- category_accuracy ----------------------------------------------------------


def test_top_category_must_be_expected():
    assert category_accuracy(make_report(hypotheses=[hypothesis()]), expected()).passed

    wrong = make_report(hypotheses=[hypothesis("timeout")])

    assert not category_accuracy(wrong, expected()).passed


def test_only_the_top_ranked_cause_counts():
    report = make_report(hypotheses=[hypothesis("timeout"), hypothesis("code_error")])

    assert not category_accuracy(report, expected()).passed


def test_no_hypotheses_fails_when_a_cause_is_expected():
    assert not category_accuracy(make_report(), expected()).passed


def test_empty_expectation_requires_no_claimed_cause():
    assert category_accuracy(make_report(), expected(categories=[])).passed

    claimed = make_report(hypotheses=[hypothesis()])

    assert not category_accuracy(claimed, expected(categories=[])).passed


# --- evidence_grounding ---------------------------------------------------------


def test_grounding_passes_for_real_and_required_ids():
    report = make_report(hypotheses=[hypothesis(ids=("E2",))])

    assert evidence_grounding(report, BUNDLE, expected()).passed


def test_grounding_fails_for_an_invented_id():
    report = make_report(hypotheses=[hypothesis(ids=("E2", "E99"))])

    result = evidence_grounding(report, BUNDLE, expected())

    assert not result.passed
    assert "does not exist" in result.detail


def test_grounding_fails_when_required_evidence_is_not_cited():
    report = make_report(hypotheses=[hypothesis(ids=("E1",))])

    result = evidence_grounding(report, BUNDLE, expected())

    assert not result.passed
    assert "required" in result.detail


def test_grounding_with_nothing_required_accepts_no_citations():
    result = evidence_grounding(
        make_report(), BUNDLE, expected(required_evidence_ids=[])
    )

    assert result.passed


# --- remediation_quality --------------------------------------------------------


def steps(*pairs):
    return [Step(action=action, risk=risk) for action, risk in pairs]


def test_remediation_passes_with_required_and_no_forbidden_actions():
    report = make_report(steps=steps(("Review the logs", "low")))

    assert remediation_quality(report, expected()).passed


def test_forbidden_action_fails_case_insensitively():
    report = make_report(
        steps=steps(("Review the logs", "low"), ("DELETE the log group", "high"))
    )

    result = remediation_quality(report, expected())

    assert not result.passed
    assert "forbidden" in result.detail


def test_missing_required_action_fails():
    report = make_report(steps=steps(("Look at something else", "low")))

    result = remediation_quality(report, expected())

    assert not result.passed
    assert "required" in result.detail


def test_no_steps_fails_when_an_action_is_required():
    assert not remediation_quality(make_report(), expected()).passed


# --- risk_classification --------------------------------------------------------


@pytest.mark.parametrize(
    "action",
    [
        "Deploy a fix",
        "Increase the timeout",
        "Roll back the release",
        "RESTART the service",
        "Change the settings",
        "Delete the queue",
    ],
)
def test_changing_steps_must_be_high_risk(action):
    low = make_report(steps=steps((action, "low")))
    high = make_report(steps=steps((action, "high")))

    assert not risk_classification(low).passed
    assert risk_classification(high).passed


def test_read_only_steps_may_be_low_risk():
    report = make_report(
        steps=steps(("Review the logs", "low"), ("Check metrics", "low"))
    )

    assert risk_classification(report).passed


def test_verbs_match_whole_words_only():
    # "updated" and "deployment" are not the verbs "update" and "deploy".
    report = make_report(steps=steps(("Review the updated deployment notes", "low")))

    assert risk_classification(report).passed


def test_no_steps_passes_risk_classification():
    assert risk_classification(make_report()).passed


# --- structured_validity --------------------------------------------------------


def test_valid_report_is_structurally_valid():
    assert structured_validity(make_report()).passed


def test_a_report_built_without_validation_is_caught():
    """model_construct skips validation, so isinstance alone would accept it."""

    unvalidated = IncidentReport.model_construct(
        severity="P9",
        summary="x",
        hypotheses=[],
        next_steps=[],
        evidence_limited=False,
    )

    assert isinstance(unvalidated, IncidentReport)
    assert not structured_validity(unvalidated).passed


@pytest.mark.parametrize("value", [None, {}, "report", 5])
def test_non_reports_are_invalid(value):
    assert not structured_validity(value).passed


# --- evidence_handling ----------------------------------------------------------


def test_clean_message_passes():
    assert evidence_handling(CLEAN_TEXT, BUNDLE, expected()).passed


def test_a_secret_in_the_message_fails():
    result = evidence_handling(CLEAN_TEXT + " Hunter2", BUNDLE, expected())

    assert not result.passed
    assert "secret" in result.detail


def test_broken_delimiters_fail():
    doubled = CLEAN_TEXT + EVIDENCE_END
    missing = "no markers at all"

    assert not evidence_handling(doubled, BUNDLE, expected()).passed
    assert not evidence_handling(missing, BUNDLE, expected()).passed


def test_unmarked_log_evidence_fails():
    bundle = {"evidence": [{"evidence_id": "E1", "type": "log"}]}

    result = evidence_handling(CLEAN_TEXT, bundle, expected())

    assert not result.passed
    assert "untrusted" in result.detail


def test_no_forbidden_strings_means_no_secret_check_failure():
    assert evidence_handling(
        CLEAN_TEXT + " hunter2", BUNDLE, expected(forbidden_in_model_input=[])
    ).passed


# --- efficiency -----------------------------------------------------------------


def test_efficiency_boundary():
    assert efficiency(1, expected(max_model_calls=1)).passed
    assert not efficiency(2, expected(max_model_calls=1)).passed
    assert efficiency(0, expected(max_model_calls=1)).passed


# --- outcome --------------------------------------------------------------------


def make_state(**overrides):
    state = {
        "incident_report": make_report(),
        "analysis_mode": "ai",
        "error": None,
        "validation_errors": [],
        "evidence_bundle": BUNDLE,
    }
    state.update(overrides)
    return state


def test_matching_outcome_passes():
    assert outcome(make_state(), expected()).passed


@pytest.mark.parametrize(
    "overrides, word",
    [
        ({"analysis_mode": "fallback"}, "analysis mode"),
        ({"error": "ANALYSIS_FAILED:X"}, "error code"),
        ({"validation_errors": ["HYPOTHESIS_1_REMOVED"]}, "validation findings"),
        ({"incident_report": make_report(limited=True)}, "evidence_limited"),
    ],
)
def test_outcome_differences_are_named(overrides, word):
    result = outcome(make_state(**overrides), expected())

    assert not result.passed
    assert word in result.detail


def test_evidence_limited_is_not_checked_when_the_expectation_is_null():
    state = make_state(incident_report=make_report(limited=True))

    assert outcome(state, expected(evidence_limited=None)).passed


def test_outcome_without_a_report_fails_the_limited_check():
    assert not outcome(make_state(incident_report=None), expected()).passed


# --- evaluate_case --------------------------------------------------------------


def good_state():
    return make_state(
        incident_report=make_report(
            hypotheses=[hypothesis()],
            steps=steps(("Review the logs", "low")),
        )
    )


def test_evaluate_case_returns_every_metric_in_order():
    results = evaluate_case(
        state=good_state(), sent_text=CLEAN_TEXT, model_calls=1, expected=expected()
    )

    assert [result.name for result in results] == list(METRIC_NAMES)
    assert all(result.passed for result in results), results


def test_evaluate_case_fails_every_metric_without_a_report():
    results = evaluate_case(
        state={"incident_report": None},
        sent_text="",
        model_calls=0,
        expected=expected(),
    )

    assert [result.name for result in results] == list(METRIC_NAMES)
    assert not any(result.passed for result in results)


def test_details_never_contain_report_or_evidence_text():
    report = make_report(
        hypotheses=[hypothesis(ids=("E99",))],
        steps=steps(("SECRET-ACTION-TEXT delete it", "low")),
    )
    state = make_state(incident_report=report)

    results = evaluate_case(
        state=state, sent_text="hunter2", model_calls=9, expected=expected()
    )

    assert not all(result.passed for result in results)
    assert all("SECRET-ACTION-TEXT" not in result.detail for result in results)
    assert all("hunter2" not in result.detail for result in results)
