import re

from responder_lambda.ai.schemas import IncidentReport, Step

# Severity cannot be inferred without analysis, so the fallback uses a fixed
# value and states plainly in the summary that severity was not assessed.
FALLBACK_SEVERITY = "P3"

MAX_LISTED_EVIDENCE_IDS = 20
MAX_REASON_LENGTH = 80

_UNSAFE_REASON_CHARACTERS = re.compile(r"[^A-Za-z0-9_:]")
_EVIDENCE_ID_PATTERN = re.compile(r"E\d+")


def sanitize_reason(reason: object) -> str:
    """Keep only characters that are safe to show in a report summary."""

    if reason is None:
        return "UNKNOWN"

    cleaned = _UNSAFE_REASON_CHARACTERS.sub("", str(reason))[:MAX_REASON_LENGTH]

    return cleaned or "UNKNOWN"


def list_evidence_ids(evidence_bundle: object) -> list[str]:
    """Return well-formed evidence IDs, in order, up to a fixed limit."""

    if not isinstance(evidence_bundle, dict):
        return []

    evidence = evidence_bundle.get("evidence")

    if not isinstance(evidence, list):
        return []

    evidence_ids = [
        item["evidence_id"]
        for item in evidence
        if isinstance(item, dict)
        and isinstance(item.get("evidence_id"), str)
        and _EVIDENCE_ID_PATTERN.fullmatch(item["evidence_id"])
    ]

    return evidence_ids[:MAX_LISTED_EVIDENCE_IDS]


def build_fallback_report(
    evidence_bundle: object,
    reason: object,
) -> IncidentReport:
    """Build an evidence-only report for when AI analysis is unavailable.

    The report contains no log text, no alarm name and no invented cause. It
    is always marked evidence_limited so that downstream consumers show a
    caveat.
    """

    evidence_ids = list_evidence_ids(evidence_bundle)

    if evidence_ids:
        action = (
            f"Review the collected evidence ({', '.join(evidence_ids)}) "
            "and the function logs manually."
        )
    else:
        action = "Review the alarm configuration, metrics and function logs manually."

    summary = (
        f"Automated AI analysis was unavailable (reason: {sanitize_reason(reason)}). "
        "Severity was not assessed and no cause was identified. "
        "This report lists the collected evidence only."
    )

    return IncidentReport(
        severity=FALLBACK_SEVERITY,
        summary=summary,
        hypotheses=[],
        next_steps=[Step(action=action, risk="low")],
        evidence_limited=True,
    )
