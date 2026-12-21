import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

Clock = Callable[[], float]


@dataclass(frozen=True)
class TimeBudget:
    """Track how much time AI work may still use before the Lambda deadline.

    A reserve is always held back so there is time left to build the
    evidence-only fallback report. The monotonic clock is used because it
    cannot jump when the system clock changes, and it can be replaced in tests.
    """

    deadline: float | None  # Clock reading when the Lambda is stopped. None = no limit.
    reserve_seconds: float = 0.0
    clock: Clock = time.monotonic

    def __post_init__(self) -> None:
        if not math.isfinite(self.reserve_seconds) or self.reserve_seconds < 0:
            raise ValueError("reserve_seconds must be a finite number, zero or more")

    @classmethod
    def unbounded(
        cls,
        *,
        reserve_seconds: float = 0.0,
        clock: Clock = time.monotonic,
    ) -> "TimeBudget":
        """A budget with no deadline, for local runs and tests."""

        return cls(deadline=None, reserve_seconds=reserve_seconds, clock=clock)

    @classmethod
    def from_remaining_seconds(
        cls,
        remaining_seconds: float,
        *,
        reserve_seconds: float = 0.0,
        clock: Clock = time.monotonic,
    ) -> "TimeBudget":
        """Start a budget that ends the given number of seconds from now."""

        # Negative or NaN remaining time means no time at all. Fail safe.
        if math.isnan(remaining_seconds) or remaining_seconds < 0:
            remaining_seconds = 0.0

        return cls(
            deadline=clock() + remaining_seconds,
            reserve_seconds=reserve_seconds,
            clock=clock,
        )

    @classmethod
    def from_lambda_context(
        cls,
        context: Any,
        *,
        reserve_seconds: float = 0.0,
        clock: Clock = time.monotonic,
    ) -> "TimeBudget":
        """Build a budget from an AWS Lambda context object.

        Only get_remaining_time_in_millis() is used, so no AWS package is
        imported. A context of None gives an unbounded budget.
        """

        if context is None:
            return cls.unbounded(reserve_seconds=reserve_seconds, clock=clock)

        get_remaining_time = getattr(context, "get_remaining_time_in_millis", None)

        if not callable(get_remaining_time):
            raise TypeError("context must provide get_remaining_time_in_millis()")

        return cls.from_remaining_seconds(
            float(get_remaining_time()) / 1000,
            reserve_seconds=reserve_seconds,
            clock=clock,
        )

    def remaining(self) -> float:
        """Seconds until the hard deadline. Infinite when there is no deadline."""

        if self.deadline is None:
            return math.inf

        return max(0.0, self.deadline - self.clock())

    def available(self) -> float:
        """Seconds AI work may still use, after holding back the reserve."""

        return max(0.0, self.remaining() - self.reserve_seconds)

    def can_start(self, seconds: float) -> bool:
        """True if work of this length fits and the reserve stays intact."""

        return self.available() >= seconds

    def attempt_timeout(self, requested_seconds: float) -> float:
        """Cap a per-attempt timeout to the time that is actually available."""

        return min(requested_seconds, self.available())
