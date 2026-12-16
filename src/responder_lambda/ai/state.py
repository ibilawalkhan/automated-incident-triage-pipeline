from typing import Literal, NotRequired, TypedDict

from responder_lambda.ai.schemas import IncidentReport


class IncidentAnalysisState(TypedDict):
    """Shared data passed between incident analysis workflow nodes."""

    event: dict
    evidence_bundle: NotRequired[dict | None]
    incident_report: NotRequired[IncidentReport | None]
    validation_errors: NotRequired[list[str]]
    error: NotRequired[str | None]

    # "ai" when the model's report passed validation. "fallback" when the report
    # was built from evidence only. Kept in state, not on IncidentReport, because
    # that schema is sent to the model.
    analysis_mode: NotRequired[Literal["ai", "fallback"]]
