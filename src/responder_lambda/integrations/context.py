import hashlib
import re
from dataclasses import dataclass

from responder_lambda.integrations.common.sanitize import clean_text

_SAFE_CODE = re.compile(r"[^A-Za-z0-9_:]")

KEY_LENGTH = 16


@dataclass(frozen=True)
class IncidentContext:
    """Facts about one incident that Slack and Jira messages share."""

    alarm_name: str
    region: str
    incident_key: str
    analysis_mode: str
    error_code: str | None


def compute_incident_key(event: dict) -> str:
    """A stable key for one alarm transition.

    The same SQS message always gives the same key, so a retry can be
    recognised. Missing fields raise an error instead of guessing, because a
    guessed key could make two different incidents look like one.
    """

    detail = event.get("detail") if isinstance(event, dict) else None
    state = detail.get("state") if isinstance(detail, dict) else None

    alarm_name = detail.get("alarmName") if isinstance(detail, dict) else None
    region = event.get("region") if isinstance(event, dict) else None
    timestamp = (state.get("timestamp") if isinstance(state, dict) else None) or (
        event.get("time") if isinstance(event, dict) else None
    )

    for label, value in (
        ("alarm name", alarm_name),
        ("region", region),
        ("timestamp", timestamp),
    ):
        if not isinstance(value, str) or not value:
            raise ValueError(f"Cannot build an incident key: {label} is missing")

    material = f"{region}\x1f{alarm_name}\x1f{timestamp}"

    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:KEY_LENGTH]


def build_incident_context(state: dict, event: dict) -> IncidentContext:
    detail = event.get("detail") if isinstance(event, dict) else {}
    error = state.get("error")

    return IncidentContext(
        alarm_name=clean_text(
            detail.get("alarmName") if isinstance(detail, dict) else None,
            100,
            single_line=True,
        )
        or "UNKNOWN",
        region=clean_text(event.get("region"), 30, single_line=True) or "UNKNOWN",
        incident_key=compute_incident_key(event),
        analysis_mode=clean_text(state.get("analysis_mode"), 20, single_line=True)
        or "unknown",
        error_code=_SAFE_CODE.sub("", str(error))[:100] if error else None,
    )
