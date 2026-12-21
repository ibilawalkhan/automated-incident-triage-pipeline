"""Offline runner for the golden incident snapshots.

Each snapshot holds canned AWS responses, a scripted fake provider output and
the expected outcome. The runner feeds them through the real evidence
collector, workflow graph, validation and fallback, so only AWS and the model
are fake. No network, no credentials and no real sleeping.
"""

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import httpx
import openai
from golden_metrics import METRIC_NAMES, MetricResult, evaluate_case

from responder_lambda.ai.graph import analyze_alarm
from responder_lambda.config import EvidenceConfig

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"

REQUIRED_KEYS = {"name", "description", "event", "aws", "model_script", "expected"}

# Settings that could change a run. They are removed while the runner works, so
# the result never depends on the developer's environment.
HERMETIC_PREFIXES = ("AI_", "INCIDENT_", "LANGSMITH_", "LANGCHAIN_")
HERMETIC_NAMES = ("OPENAI_API_KEY", "OPENAI_SECRET_ID")


@dataclass(frozen=True)
class CaseResult:
    name: str
    metrics: list[MetricResult]
    model_calls: int

    @property
    def passed(self) -> bool:
        return all(metric.passed for metric in self.metrics)


@dataclass(frozen=True)
class EvalSummary:
    cases: list[CaseResult]

    @property
    def passed(self) -> bool:
        return bool(self.cases) and all(case.passed for case in self.cases)

    def pass_rate(self, metric_name: str) -> float:
        results = [
            metric.passed
            for case in self.cases
            for metric in case.metrics
            if metric.name == metric_name
        ]

        return sum(results) / len(results) if results else 0.0


def load_snapshots(directory: Path = GOLDEN_DIR) -> list[dict]:
    snapshots = []

    for path in sorted(directory.glob("*.json")):
        snapshot = json.loads(path.read_text(encoding="utf-8"))

        missing = REQUIRED_KEYS - snapshot.keys()

        if missing:
            raise ValueError(f"{path.name} is missing keys: {sorted(missing)}")

        snapshots.append(snapshot)

    return snapshots


class ScriptedChatModel:
    """Fake provider that replays the snapshot's scripted outputs.

    The last scripted outcome repeats if the pipeline asks again, for example
    on retries. It never performs a network request.
    """

    def __init__(self, script: list) -> None:
        self.script = script
        self.received_messages: list = []

    def with_structured_output(self, _schema):
        return self

    def invoke(self, messages, **_kwargs):
        self.received_messages.append(messages)

        item = self.script[min(len(self.received_messages), len(self.script)) - 1]

        if isinstance(item, dict) and "__error__" in item:
            raise _scripted_error(item["__error__"])

        return item


def _scripted_error(kind: str) -> Exception:
    if kind == "rate_limit":
        response = httpx.Response(
            429, request=httpx.Request("POST", "https://scripted.invalid")
        )
        return openai.RateLimitError("scripted", response=response, body=None)

    raise ValueError(f"Unknown scripted error: {kind}")


def build_aws_clients(snapshot: dict) -> tuple[Mock, Mock]:
    aws = snapshot["aws"]
    cloudwatch = Mock()
    logs = Mock()

    cloudwatch.describe_alarms.return_value = {"MetricAlarms": [aws["alarm"]]}
    cloudwatch.get_metric_data.return_value = {
        "MetricDataResults": [
            {
                **result,
                "Timestamps": [datetime.fromisoformat(t) for t in result["Timestamps"]],
            }
            for result in aws["metrics"]
        ]
    }
    logs.filter_log_events.return_value = {"events": aws["logs"]}

    return cloudwatch, logs


@contextmanager
def hermetic_environment() -> Iterator[None]:
    removed = {
        name: value
        for name, value in os.environ.items()
        if name.startswith(HERMETIC_PREFIXES) or name in HERMETIC_NAMES
    }

    for name in removed:
        del os.environ[name]

    try:
        yield
    finally:
        os.environ.update(removed)


def run_snapshot(snapshot: dict) -> CaseResult:
    cloudwatch, logs = build_aws_clients(snapshot)
    model = ScriptedChatModel(snapshot["model_script"])

    state = analyze_alarm(
        snapshot["event"],
        model=model,
        cloudwatch_client=cloudwatch,
        logs_client=logs,
        evidence_config=EvidenceConfig(),
        sleep=lambda _seconds: None,
        jitter=lambda: 1.0,
    )

    sent_text = (
        " ".join(str(message.content) for message in model.received_messages[0])
        if model.received_messages
        else ""
    )

    metrics = evaluate_case(
        state=state,
        sent_text=sent_text,
        model_calls=len(model.received_messages),
        expected=snapshot["expected"],
    )

    return CaseResult(snapshot["name"], metrics, len(model.received_messages))


def run_all(snapshots: list[dict] | None = None) -> EvalSummary:
    snapshots = load_snapshots() if snapshots is None else snapshots

    with hermetic_environment():
        return EvalSummary([run_snapshot(snapshot) for snapshot in snapshots])


def format_summary(summary: EvalSummary) -> str:
    lines = [
        "Golden incident evaluation (scripted fake provider, no network)",
        "This checks the pipeline and the metrics. It does not measure model quality.",
        "",
        f"{'case':<20}{'calls':>6}  result",
    ]

    for case in summary.cases:
        failed = [metric.name for metric in case.metrics if not metric.passed]
        result = "pass" if not failed else "FAIL: " + ", ".join(failed)
        lines.append(f"{case.name:<20}{case.model_calls:>6}  {result}")

    lines += ["", f"{'metric':<22}pass rate"]

    for name in METRIC_NAMES:
        lines.append(f"{name:<22}{summary.pass_rate(name):>8.0%}")

    lines += ["", "OVERALL: " + ("PASS" if summary.passed else "FAIL")]

    return "\n".join(lines)
