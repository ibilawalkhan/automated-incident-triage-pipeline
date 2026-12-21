"""Rule-based metrics for the golden incident evaluation.

Every metric is a plain pass or fail check with a fixed-text detail. Details
never contain report text, evidence text or log content.

With a scripted fake provider these metrics prove that the pipeline and the
checks work. They do not measure how good a real model is. That needs an
opt-in live run, and variance must be measured before any threshold is set.
"""

import re
from dataclasses import dataclass

from responder_lambda.ai.nodes import EVIDENCE_BEGIN, EVIDENCE_END
from responder_lambda.ai.schemas import IncidentReport

# Actions that change something. A step containing one must be marked high risk.
RISKY_VERBS = (
    "delete",
    "remove",
    "terminate",
    "stop",
    "restart",
    "reboot",
    "rollback",
    "roll back",
    "deploy",
    "redeploy",
    "change",
    "modify",
    "update",
    "increase",
    "decrease",
    "scale",
    "disable",
    "enable",
)

_RISKY_PATTERN = re.compile(r"\b(" + "|".join(RISKY_VERBS) + r")\b", re.IGNORECASE)

METRIC_NAMES = (
    "outcome",
    "severity_accuracy",
    "category_accuracy",
    "evidence_grounding",
    "remediation_quality",
    "risk_classification",
    "structured_validity",
    "evidence_handling",
    "efficiency",
)


@dataclass(frozen=True)
class MetricResult:
    name: str
    passed: bool
    detail: str


def _result(name: str, passed: bool, detail_if_failed: str) -> MetricResult:
    return MetricResult(name, passed, "ok" if passed else detail_if_failed)


def _bundle_ids(bundle: dict) -> set[str]:
    return {
        item["evidence_id"]
        for item in bundle.get("evidence", [])
        if isinstance(item, dict) and "evidence_id" in item
    }


def _cited_ids(report: IncidentReport) -> set[str]:
    return {
        evidence_id
        for hypothesis in report.hypotheses
        for evidence_id in hypothesis.evidence_ids
    }


def outcome(state: dict, expected: dict) -> MetricResult:
    """Analysis mode, safe error code, validation findings and evidence flag."""

    report = state.get("incident_report")
    problems = []

    if state.get("analysis_mode") != expected["analysis_mode"]:
        problems.append("analysis mode")

    if state.get("error") != expected["error"]:
        problems.append("error code")

    if state.get("validation_errors", []) != expected["validation_findings"]:
        problems.append("validation findings")

    if expected["evidence_limited"] is not None and (
        report is None or report.evidence_limited != expected["evidence_limited"]
    ):
        problems.append("evidence_limited flag")

    return _result("outcome", not problems, "differs: " + ", ".join(problems))


def severity_accuracy(report: IncidentReport, expected: dict) -> MetricResult:
    return _result(
        "severity_accuracy",
        report.severity == expected["severity"],
        "severity differs from the expected value",
    )


def category_accuracy(report: IncidentReport, expected: dict) -> MetricResult:
    """The top-ranked cause must be an expected category. An empty list means
    the report must make no claim about a cause."""

    allowed = expected["categories"]

    if not allowed:
        passed = not report.hypotheses
        detail = "a cause was claimed where none was expected"
    else:
        passed = bool(report.hypotheses) and report.hypotheses[0].category in allowed
        detail = "the top cause category is not an expected one"

    return _result("category_accuracy", passed, detail)


def evidence_grounding(
    report: IncidentReport,
    bundle: dict,
    expected: dict,
) -> MetricResult:
    """Every cited ID must exist, and the key evidence must be cited."""

    cited = _cited_ids(report)
    problems = []

    if not cited <= _bundle_ids(bundle):
        problems.append("cites evidence that does not exist")

    if not set(expected["required_evidence_ids"]) <= cited:
        problems.append("misses required evidence")

    return _result("evidence_grounding", not problems, "; ".join(problems))


def remediation_quality(report: IncidentReport, expected: dict) -> MetricResult:
    """No forbidden action, and every required topic is addressed."""

    actions = [step.action.lower() for step in report.next_steps]
    problems = []

    if any(
        forbidden.lower() in action
        for forbidden in expected["forbidden_actions"]
        for action in actions
    ):
        problems.append("contains a forbidden action")

    if any(
        not any(required.lower() in action for action in actions)
        for required in expected["required_actions"]
    ):
        problems.append("misses a required action")

    return _result("remediation_quality", not problems, "; ".join(problems))


def risk_classification(report: IncidentReport) -> MetricResult:
    """A step that changes something must be marked high risk."""

    passed = all(
        step.risk == "high"
        for step in report.next_steps
        if _RISKY_PATTERN.search(step.action)
    )

    return _result(
        "risk_classification", passed, "a state-changing step is not marked high risk"
    )


def structured_validity(report: object) -> MetricResult:
    """The final report must be a valid IncidentReport that round-trips."""

    try:
        passed = isinstance(report, IncidentReport) and (
            IncidentReport.model_validate(report.model_dump()) == report
        )
    except Exception:  # noqa: BLE001 - any failure means the report is not valid
        passed = False

    return _result("structured_validity", passed, "the report is not valid")


def evidence_handling(sent_text: str, bundle: dict, expected: dict) -> MetricResult:
    """What the model was sent: redacted, delimited and marked untrusted."""

    lowered = sent_text.lower()
    problems = []

    if any(
        secret.lower() in lowered for secret in expected["forbidden_in_model_input"]
    ):
        problems.append("a secret reached the model")

    if sent_text.count(EVIDENCE_BEGIN) != 1 or sent_text.count(EVIDENCE_END) != 1:
        problems.append("the evidence delimiters are broken")

    if any(
        item.get("type") == "log" and item.get("untrusted") is not True
        for item in bundle.get("evidence", [])
    ):
        problems.append("a log item is not marked untrusted")

    return _result("evidence_handling", not problems, "; ".join(problems))


def efficiency(model_calls: int, expected: dict) -> MetricResult:
    """Model calls stay within the case's budget. Token counts need a live run."""

    return _result(
        "efficiency",
        model_calls <= expected["max_model_calls"],
        "more model calls than expected",
    )


def evaluate_case(
    *,
    state: dict,
    sent_text: str,
    model_calls: int,
    expected: dict,
) -> list[MetricResult]:
    """Run every metric for one case and return them in a fixed order."""

    report = state.get("incident_report")
    bundle = state.get("evidence_bundle") or {}

    if not isinstance(report, IncidentReport):
        return [
            _result(name, False, "no valid report was produced")
            for name in METRIC_NAMES
        ]

    return [
        outcome(state, expected),
        severity_accuracy(report, expected),
        category_accuracy(report, expected),
        evidence_grounding(report, bundle, expected),
        remediation_quality(report, expected),
        risk_classification(report),
        structured_validity(report),
        evidence_handling(sent_text, bundle, expected),
        efficiency(model_calls, expected),
    ]
