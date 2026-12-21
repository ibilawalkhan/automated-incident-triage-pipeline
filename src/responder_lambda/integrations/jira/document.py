import re

from responder_lambda.ai.schemas import IncidentReport
from responder_lambda.integrations.common.sanitize import clean_text
from responder_lambda.integrations.context import IncidentContext

MAX_SUMMARY_LENGTH = 255

BASE_LABEL = "incident-copilot"
KEY_LABEL_PREFIX = "incident-key-"

_PROJECT_KEY = re.compile(r"^[A-Z][A-Z0-9_]{1,9}$")
_LABEL = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
_ISSUE_KEY = re.compile(r"^[A-Z][A-Z0-9_]+-\d+$")


def _checked_label(label: str) -> str:
    """Labels go into a JQL query, so only a strict character set is allowed."""

    if not _LABEL.fullmatch(label):
        raise ValueError("Unsafe Jira label")

    return label


def incident_label(incident_key: str) -> str:
    # An empty key would give every incident the same label, so duplicate
    # protection would hide real incidents.
    if not isinstance(incident_key, str) or not incident_key:
        raise ValueError("Unsafe Jira label")

    return _checked_label(f"{KEY_LABEL_PREFIX}{incident_key}")


# --- Atlassian Document Format helpers ------------------------------------------
# Jira rejects empty text nodes and empty lists, so both are avoided.


def _text(value: str) -> dict:
    return {"type": "text", "text": value or "-"}


def _paragraph(value: str) -> dict:
    return {"type": "paragraph", "content": [_text(value)]}


def _heading(value: str) -> dict:
    return {
        "type": "heading",
        "attrs": {"level": 3},
        "content": [_text(value)],
    }


def _bullets(items: list[str]) -> dict:
    return {
        "type": "bulletList",
        "content": [
            {"type": "listItem", "content": [_paragraph(item)]} for item in items
        ],
    }


def _hypothesis_items(report: IncidentReport) -> list[str]:
    if not report.hypotheses:
        return ["No probable cause could be identified from the evidence."]

    return [
        f"{clean_text(h.category, 30, single_line=True)} "
        f"({clean_text(h.confidence, 10, single_line=True)}): "
        f"{clean_text(h.cause, 300, single_line=True)} "
        f"[evidence: "
        f"{', '.join(clean_text(i, 10, single_line=True) for i in h.evidence_ids) or 'none'}]"
        for h in report.hypotheses
    ]


def _step_items(report: IncidentReport) -> list[str]:
    if not report.next_steps:
        return ["No actions recommended."]

    return [
        f"[{clean_text(step.risk, 10, single_line=True)} risk] "
        f"{clean_text(step.action, 300, single_line=True)}"
        for step in report.next_steps
    ]


def build_jira_issue(
    report: IncidentReport,
    context: IncidentContext,
    *,
    project_key: str,
    issue_type: str = "Task",
) -> dict:
    """Build the body for Jira's create-issue call (REST API v3)."""

    if not _PROJECT_KEY.fullmatch(project_key):
        raise ValueError("Invalid Jira project key")

    fallback = context.analysis_mode == "fallback"

    title = (
        f"[{report.severity}] Incident (AI analysis unavailable): {context.alarm_name}"
        if fallback
        else f"[{report.severity}] Incident: {context.alarm_name}"
    )

    content = []

    if fallback:
        content.append(
            _paragraph(
                "AI analysis was unavailable. This is an evidence-only report and the "
                "severity was not assessed."
            )
        )

    content += [
        _paragraph(clean_text(report.summary, 700)),
        _heading("Probable causes"),
        _bullets(_hypothesis_items(report)),
        _heading("Recommended actions"),
        _bullets(_step_items(report)),
        _heading("Details"),
        _bullets(
            [
                f"Alarm: {context.alarm_name}",
                f"Region: {clean_text(context.region, 30, single_line=True)}",
                f"Analysis mode: {clean_text(context.analysis_mode, 20, single_line=True)}",
                f"Incident key: {clean_text(context.incident_key, 20, single_line=True)}",
                "Evidence limited: " + ("yes" if report.evidence_limited else "no"),
            ]
            + (
                [f"Reason: {clean_text(context.error_code, 100, single_line=True)}"]
                if fallback and context.error_code
                else []
            )
        ),
    ]

    return {
        "fields": {
            "project": {"key": project_key},
            "summary": clean_text(title, MAX_SUMMARY_LENGTH, single_line=True),
            "issuetype": {"name": issue_type},
            "labels": [
                BASE_LABEL,
                incident_label(context.incident_key),
                f"severity-{report.severity.lower()}",
            ],
            "description": {"type": "doc", "version": 1, "content": content},
        }
    }
