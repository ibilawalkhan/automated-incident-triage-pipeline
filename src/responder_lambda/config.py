import os
from dataclasses import dataclass


@dataclass(frozen=True)
class EvidenceConfig:
    """Bound AWS evidence retrieval to control cost and data exposure."""

    log_window_minutes: int = 15
    metric_window_minutes: int = 15
    window_after_minutes: int = 5
    max_log_events: int = 200
    max_log_evidence_bytes: int = 16_000

    @classmethod
    def from_env(cls) -> "EvidenceConfig":
        return cls(
            log_window_minutes=int(os.getenv("EVIDENCE_LOG_WINDOW_MINUTES", "15")),
            metric_window_minutes=int(
                os.getenv("EVIDENCE_METRIC_WINDOW_MINUTES", "15")
            ),
            window_after_minutes=int(os.getenv("EVIDENCE_WINDOW_AFTER_MINUTES", "5")),
            max_log_events=int(os.getenv("EVIDENCE_MAX_LOG_EVENTS", "200")),
            max_log_evidence_bytes=int(os.getenv("EVIDENCE_MAX_LOG_BYTES", "16000")),
        )

    def __post_init__(self) -> None:
        values = (
            self.log_window_minutes,
            self.metric_window_minutes,
            self.max_log_events,
            self.max_log_evidence_bytes,
        )

        if any(value <= 0 for value in values):
            raise ValueError("Evidence limits must be positive")

        if self.window_after_minutes < 0:
            raise ValueError("Window after minutes cannot be negative")
