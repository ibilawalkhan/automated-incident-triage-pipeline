from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Hypothesis(BaseModel):
    """A probable explanation for the incident."""

    model_config = ConfigDict(extra="forbid")

    cause: str = Field(min_length=1)
    category: Literal[
        "code_error",
        "timeout",
        "throttling",
        "dependency",
        "config_change",
        "unknown",
    ]
    confidence: Literal["low", "medium", "high"]
    evidence_ids: list[str] = Field(default_factory=list)


class Step(BaseModel):
    """A recommended corrective action."""

    model_config = ConfigDict(extra="forbid")

    action: str = Field(min_length=1)
    risk: Literal["low", "high"]


class IncidentReport(BaseModel):
    """Validated incident analysis report."""

    model_config = ConfigDict(extra="forbid")

    severity: Literal["P1", "P2", "P3"]
    summary: str = Field(min_length=1)
    hypotheses: list[Hypothesis] = Field(
        default_factory=list,
        max_length=3,
    )
    next_steps: list[Step] = Field(default_factory=list)
    evidence_limited: bool

    @field_validator("summary")
    @classmethod
    def validate_summary_sentences(cls, value: str) -> str:
        value = value.strip()

        if not value:
            raise ValueError("Summary cannot be empty.")

        sentence_count = sum(value.count(mark) for mark in (".", "!", "?"))

        if sentence_count > 3:
            raise ValueError("Summary must contain at most three sentences.")

        return value.strip()
