import pytest
from pydantic import ValidationError

from responder_lambda.ai.schemas import IncidentReport


def valid_report() -> dict:
    return {
        "severity": "P2",
        "summary": "The Lambda function experienced repeated errors.",
        "hypotheses": [
            {
                "cause": "An exception occurred during execution",
                "category": "code_error",
                "confidence": "high",
                "evidence_ids": ["E1", "E2"],
            }
        ],
        "next_steps": [
            {
                "action": "Inspect the failing Lambda execution.",
                "risk": "low",
            }
        ],
        "evidence_limited": False,
    }


def test_valid_incident_report():
    report = IncidentReport.model_validate(valid_report())

    assert report.severity == "P2"
    assert len(report.hypotheses) == 1
    assert report.hypotheses[0].evidence_ids == ["E1", "E2"]


def test_invalid_severity():
    data = valid_report()
    data["severity"] = "P0"

    with pytest.raises(ValidationError):
        IncidentReport.model_validate(data)


def test_invalid_confidence():
    data = valid_report()
    data["hypotheses"][0]["confidence"] = "very_high"

    with pytest.raises(ValidationError):
        IncidentReport.model_validate(data)


def test_more_than_three_hypotheses():
    data = valid_report()
    data["hypotheses"] = data["hypotheses"] * 4

    with pytest.raises(ValidationError):
        IncidentReport.model_validate(data)


def test_summary_more_than_three_sentences():
    data = valid_report()
    data["summary"] = (
        "First sentence. Second sentence. " "Third sentence. Fourth sentence."
    )

    with pytest.raises(ValidationError):
        IncidentReport.model_validate(data)


def test_empty_hypotheses_allowed():
    data = valid_report()
    data["hypotheses"] = []
    data["evidence_limited"] = True

    report = IncidentReport.model_validate(data)

    assert report.hypotheses == []
    assert report.evidence_limited is True
