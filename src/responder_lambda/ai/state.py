from typing import NotRequired, TypedDict

from responder_lambda.ai.schemas import IncidentReport


class IncidentAnalysisState(TypedDict):
    """Shared data passed between incident analysis workflow nodes."""

    event: dict
    evidence_bundle: NotRequired[dict | None]
    incident_report: NotRequired[IncidentReport | None]
    validation_errors: NotRequired[list[str]]
    error: NotRequired[str | None]
