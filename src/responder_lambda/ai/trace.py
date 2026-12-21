import json
import logging
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from langsmith import Client, tracing_context
from langsmith.run_helpers import get_current_run_tree

from responder_lambda.ai.nodes import PROMPT_VERSION

logger = logging.getLogger(__name__)

# Tracing is opt-in. It also needs a LangSmith key already present in the
# environment. This module never reads or stores the key itself.
TRACING_ENV = "INCIDENT_TRACING"
LANGSMITH_KEY_ENV = "LANGSMITH_API_KEY"

MAX_VALUE_LENGTH = 100
TRACE_TAGS = ["incident-copilot"]

_UNSAFE_CHARACTERS = re.compile(r"[^A-Za-z0-9_.:/\-]")


def tracing_requested() -> bool:
    """Tracing is on only when INCIDENT_TRACING is exactly "true"."""

    return os.environ.get(TRACING_ENV) == "true"


def safe_text(value: Any, max_length: int = MAX_VALUE_LENGTH) -> str | None:
    """Reduce a value to a short string of safe characters. None stays None."""

    if value is None:
        return None

    return _UNSAFE_CHARACTERS.sub("", str(value))[:max_length] or "UNKNOWN"


def build_start_metadata(
    event: Any,
    *,
    provider: str | None = None,
    model: str | None = None,
) -> dict:
    """Metadata known before the run: allowlisted fields only, never free text."""

    detail = event.get("detail") if isinstance(event, dict) else None
    alarm_name = detail.get("alarmName") if isinstance(detail, dict) else None

    return {
        "alarm_name": safe_text(alarm_name) or "UNKNOWN",
        "provider": safe_text(provider) or "UNKNOWN",
        "model": safe_text(model) or "UNKNOWN",
        "prompt_version": PROMPT_VERSION,
    }


def evidence_size_bytes(evidence_bundle: Any) -> int:
    """Size of the evidence bundle. Only the number leaves, never the content."""

    if not isinstance(evidence_bundle, dict):
        return 0

    try:
        return len(json.dumps(evidence_bundle, default=str).encode("utf-8"))
    except (TypeError, ValueError):
        return 0


def build_outcome_metadata(state: dict) -> dict:
    """Metadata known after the run. Counts and fixed codes only."""

    evidence_bundle = state.get("evidence_bundle")
    evidence = (
        evidence_bundle.get("evidence") if isinstance(evidence_bundle, dict) else None
    )
    report = state.get("incident_report")

    return {
        "analysis_mode": safe_text(state.get("analysis_mode")),
        "analysis_error": safe_text(state.get("error")),
        "severity": safe_text(getattr(report, "severity", None)),
        "evidence_item_count": len(evidence) if isinstance(evidence, list) else 0,
        "evidence_size_bytes": evidence_size_bytes(evidence_bundle),
        "validation_findings": len(state.get("validation_errors") or []),
    }


def record_outcome(state: dict) -> None:
    """Add outcome metadata to the current trace run. Does nothing when untraced."""

    run_tree = get_current_run_tree()

    if run_tree is None:
        return

    run_tree.add_metadata(build_outcome_metadata(state))


@contextmanager
def tracing_scope(
    metadata: dict,
    *,
    client_factory: Callable[..., Any] | None = None,
) -> Iterator[None]:
    """Run a block with tracing either safely on or firmly off.

    Off: tracing is explicitly disabled, so a stray LANGSMITH_TRACING variable
    in CI or on a laptop cannot switch it on.
    On: the client hides all inputs and outputs, so a trace holds timing and our
    allowlisted metadata only, never prompts, evidence or reports.
    """

    if not tracing_requested():
        with tracing_context(enabled=False):
            yield
        return

    if not os.environ.get(LANGSMITH_KEY_ENV):
        logger.warning("%s is set but no LangSmith key is configured.", TRACING_ENV)

        with tracing_context(enabled=False):
            yield
        return

    factory = client_factory or Client

    client = factory(
        hide_inputs=lambda _inputs: {},
        hide_outputs=lambda _outputs: {},
    )

    with tracing_context(
        enabled=True,
        client=client,
        metadata=metadata,
        tags=TRACE_TAGS,
    ):
        yield
