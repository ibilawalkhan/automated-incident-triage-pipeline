from responder_lambda.ai.schemas import IncidentReport
from responder_lambda.integrations.common.sanitize import clean_text, slack_text
from responder_lambda.integrations.context import IncidentContext

SEVERITY_ICONS = {
    "P1": ":red_circle:",
    "P2": ":large_orange_circle:",
    "P3": ":large_yellow_circle:",
}

# Slack allows 3000 characters in a section and 150 in a header.
MAX_SECTION_LENGTH = 3000
MAX_HEADER_LENGTH = 140


def _fit(text: str) -> str:
    """Keep a block within Slack's limit without cutting an escape in half."""

    if len(text) <= MAX_SECTION_LENGTH:
        return text

    cut = text[: MAX_SECTION_LENGTH - 3]

    # Drop a partly cut entity such as "&am" or "&lt".
    ampersand = cut.rfind("&")

    if ampersand != -1 and ";" not in cut[ampersand:]:
        cut = cut[:ampersand]

    return cut + "..."


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": _fit(text)}}


def _hypothesis_lines(report: IncidentReport) -> str:
    if not report.hypotheses:
        return "No probable cause could be identified from the evidence."

    lines = []

    for number, hypothesis in enumerate(report.hypotheses, start=1):
        evidence = ", ".join(
            slack_text(evidence_id, 10, single_line=True)
            for evidence_id in hypothesis.evidence_ids
        )
        lines.append(
            f"{number}. *{slack_text(hypothesis.category, 30, single_line=True)}* "
            f"({slack_text(hypothesis.confidence, 10, single_line=True)}): "
            f"{slack_text(hypothesis.cause, 200, single_line=True)}"
            f" _[evidence: {evidence or 'none'}]_"
        )

    return "\n".join(lines)


def _step_lines(report: IncidentReport) -> str:
    if not report.next_steps:
        return "No actions recommended."

    return "\n".join(
        f"• [{slack_text(step.risk, 10, single_line=True)} risk] "
        f"{slack_text(step.action, 250, single_line=True)}"
        for step in report.next_steps
    )


def build_slack_message(report: IncidentReport, context: IncidentContext) -> dict:
    """Build the Slack message for one incident report.

    Everything is redacted, length limited and escaped, so text from logs or
    the model cannot create mentions, links or markup.
    """

    icon = SEVERITY_ICONS.get(report.severity, ":white_circle:")
    fallback = context.analysis_mode == "fallback"

    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": clean_text(
                    f"{icon} {report.severity}: {context.alarm_name}",
                    MAX_HEADER_LENGTH,
                    single_line=True,
                ),
            },
        }
    ]

    if fallback:
        blocks.append(
            _section(
                ":warning: *AI analysis was unavailable.* This is an evidence-only "
                "report and the severity was not assessed."
            )
        )

    blocks.append(_section(slack_text(report.summary, 700)))
    blocks.append(_section("*Probable causes*\n" + _hypothesis_lines(report)))
    blocks.append(_section("*Recommended actions*\n" + _step_lines(report)))

    details = [
        f"Region: {slack_text(context.region, 30, single_line=True)}",
        f"Mode: {slack_text(context.analysis_mode, 20, single_line=True)}",
        f"Incident key: {slack_text(context.incident_key, 20, single_line=True)}",
    ]

    if report.evidence_limited:
        details.append("Evidence was limited")

    if fallback and context.error_code:
        details.append(
            f"Reason: {slack_text(context.error_code, 100, single_line=True)}"
        )

    blocks.append(
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": _fit(" | ".join(details))}],
        }
    )

    return {
        "text": slack_text(
            f"{report.severity} incident: {context.alarm_name}",
            150,
            single_line=True,
        ),
        "blocks": blocks,
    }
