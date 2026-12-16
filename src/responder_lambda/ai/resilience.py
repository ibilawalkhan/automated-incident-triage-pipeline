import logging
import math
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

from responder_lambda.ai.budget import TimeBudget
from responder_lambda.ai.errors import ErrorKind, classify_error

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Safe, fixed failure codes. Exception text is never copied into them.
FAILURE_NOT_CONFIGURED = "NOT_CONFIGURED"
FAILURE_PERMANENT = "PERMANENT"
FAILURE_INVALID_OUTPUT = "INVALID_OUTPUT"
FAILURE_RETRIES_EXHAUSTED = "RETRIES_EXHAUSTED"
FAILURE_OUT_OF_TIME = "OUT_OF_TIME"


@dataclass(frozen=True)
class RetryPolicy:
    """How many times to try, how long to wait, and how long each try may take."""

    max_attempts: int = 3  # total tries, including the one repair try
    base_delay_seconds: float = 1.0  # wait before the 2nd try, doubling after that
    max_delay_seconds: float = 8.0
    attempt_timeout_seconds: float = 15.0
    min_attempt_seconds: float = 1.0  # shortest try worth starting

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

        for name in (
            "base_delay_seconds",
            "max_delay_seconds",
            "attempt_timeout_seconds",
            "min_attempt_seconds",
        ):
            value = getattr(self, name)

            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite number, zero or more")

        # A zero minimum would let the loop "start" an attempt with no time at all.
        if self.min_attempt_seconds <= 0 or self.attempt_timeout_seconds <= 0:
            raise ValueError("attempt timeouts must be greater than zero")

        if self.min_attempt_seconds > self.attempt_timeout_seconds:
            raise ValueError(
                "min_attempt_seconds cannot exceed attempt_timeout_seconds"
            )

        if self.max_delay_seconds < self.base_delay_seconds:
            raise ValueError("max_delay_seconds cannot be below base_delay_seconds")


@dataclass(frozen=True)
class Outcome(Generic[T]):
    """Result of a resilient call. Either a value or a safe failure code."""

    value: T | None
    failure: str | None
    attempts: int

    @property
    def ok(self) -> bool:
        return self.failure is None


Operation = Callable[..., T]


def backoff_delay(
    retry_number: int,
    policy: RetryPolicy,
    jitter: Callable[[], float],
) -> float:
    """Seconds to wait before retry number 1, 2, 3...

    Doubles each time up to the cap. "Equal jitter" then picks a point between
    half and all of that delay, so many Lambdas do not retry in lock step.
    """

    capped = min(
        policy.max_delay_seconds,
        policy.base_delay_seconds * (2 ** (retry_number - 1)),
    )

    return capped * (0.5 + 0.5 * jitter())


def call_with_resilience(
    operation: Operation[T],
    *,
    policy: RetryPolicy,
    budget: TimeBudget,
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] = random.random,
) -> Outcome[T]:
    """Run operation(timeout=..., repair=...) with retries inside a time budget.

    - Transient errors are retried with backoff.
    - Permanent and not-configured errors stop at once.
    - Invalid output gets exactly one repair try (repair=True), then stops.
    - No attempt starts unless it fits in the budget with the reserve intact.

    The function never raises for operation errors and never exposes their text.
    """

    repair = False
    repair_used = False
    last_type = "UNKNOWN"

    for attempt in range(1, policy.max_attempts + 1):
        if not budget.can_start(policy.min_attempt_seconds):
            return Outcome(
                None, _with_type(FAILURE_OUT_OF_TIME, last_type), attempt - 1
            )

        timeout = budget.attempt_timeout(policy.attempt_timeout_seconds)

        try:
            value = operation(timeout=timeout, repair=repair)
        except Exception as error:  # noqa: BLE001 - provider errors vary; text is never logged
            last_type = type(error).__name__
            kind = classify_error(error)

            logger.warning(
                "AI attempt failed",
                extra={"attempt": attempt, "kind": kind.value, "error_type": last_type},
            )

            if kind is ErrorKind.NOT_CONFIGURED:
                return Outcome(None, FAILURE_NOT_CONFIGURED, attempt)

            if kind is ErrorKind.PERMANENT:
                return Outcome(None, _with_type(FAILURE_PERMANENT, last_type), attempt)

            if kind is ErrorKind.INVALID_OUTPUT:
                if repair_used:
                    return Outcome(None, FAILURE_INVALID_OUTPUT, attempt)

                repair = True
                repair_used = True
                continue  # repair immediately; the model, not the network, was at fault

            # TRANSIENT: wait, unless the wait plus a useful attempt cannot fit.
            if attempt == policy.max_attempts:
                break

            delay = backoff_delay(attempt, policy, jitter)

            if budget.available() < delay + policy.min_attempt_seconds:
                return Outcome(
                    None, _with_type(FAILURE_OUT_OF_TIME, last_type), attempt
                )

            sleep(delay)
        else:
            return Outcome(value, None, attempt)

    return Outcome(
        None,
        _with_type(FAILURE_RETRIES_EXHAUSTED, last_type),
        policy.max_attempts,
    )


def _with_type(code: str, error_type: str) -> str:
    return f"{code}:{error_type}"
