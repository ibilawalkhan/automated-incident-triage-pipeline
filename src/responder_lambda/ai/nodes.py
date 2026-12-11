from typing import Any

from responder_lambda.ai.state import IncidentAnalysisState
from responder_lambda.config import EvidenceConfig
from responder_lambda.evidence.collector import collect_evidence


def collect_evidence_node(
    state: IncidentAnalysisState,
    *,
    cloudwatch_client: Any = None,
    logs_client: Any = None,
    config: EvidenceConfig | None = None,
) -> dict:
    """Collect sanitized AWS evidence and add it to workflow state."""

    evidence_bundle = collect_evidence(
        event=state["event"],
        cloudwatch_client=cloudwatch_client,
        logs_client=logs_client,
        config=config,
    )

    if evidence_bundle.get("ignored"):
        return {
            "evidence_bundle": evidence_bundle,
            "incident_report": None,
            "validation_errors": [],
            "error": None,
        }

    return {
        "evidence_bundle": evidence_bundle,
        "incident_report": None,
        "validation_errors": [],
        "error": None,
    }
