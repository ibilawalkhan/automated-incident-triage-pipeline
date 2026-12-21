from responder_lambda.ai.schemas import IncidentReport


def get_valid_evidence_ids(evidence_bundle: dict) -> set[str]:
    """Return the evidence IDs that genuinely exist in the bundle."""

    evidence = evidence_bundle.get("evidence", [])

    return {
        item["evidence_id"]
        for item in evidence
        if isinstance(item, dict) and isinstance(item.get("evidence_id"), str)
    }


def validate_report(
    report: IncidentReport,
    evidence_bundle: dict,
) -> tuple[IncidentReport, list[str]]:
    """Check a model-generated report against the real evidence.

    Policy:
    - Citations to evidence IDs that do not exist are removed.
    - A hypothesis left without any valid citation is dropped.
    - If anything was removed, the evidence bundle is itself limited, or no
      hypothesis remains, evidence_limited is forced to True. It is never
      lowered. A report with no cause is inconclusive by definition.

    Findings are fixed codes with a hypothesis position. The model's own
    evidence ID strings are untrusted and are never copied into them.
    """

    valid_ids = get_valid_evidence_ids(evidence_bundle)

    findings: list[str] = []
    kept_hypotheses = []

    for position, hypothesis in enumerate(report.hypotheses, start=1):
        # dict.fromkeys removes duplicates but keeps the original order.
        cited_ids = list(dict.fromkeys(hypothesis.evidence_ids))
        valid_cited_ids = [
            evidence_id for evidence_id in cited_ids if evidence_id in valid_ids
        ]

        if not cited_ids:
            findings.append(f"HYPOTHESIS_{position}_NO_EVIDENCE_CITED")
        elif len(valid_cited_ids) != len(cited_ids):
            findings.append(f"HYPOTHESIS_{position}_INVALID_EVIDENCE_ID")

        if not valid_cited_ids:
            findings.append(f"HYPOTHESIS_{position}_REMOVED")
            continue

        kept_hypotheses.append(
            hypothesis.model_copy(update={"evidence_ids": valid_cited_ids})
        )

    evidence_limited = (
        report.evidence_limited
        or evidence_bundle.get("evidence_limited") is True
        or bool(findings)
        or not kept_hypotheses
    )

    # Rebuild through model_validate so every schema rule is checked again.
    checked_report = IncidentReport.model_validate(
        {
            **report.model_dump(),
            "hypotheses": [item.model_dump() for item in kept_hypotheses],
            "evidence_limited": evidence_limited,
        }
    )

    return checked_report, findings
