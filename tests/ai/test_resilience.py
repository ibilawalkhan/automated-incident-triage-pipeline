import logging
import math

import httpx
import openai
import pytest
from pydantic import BaseModel, ValidationError

from responder_lambda.ai.budget import TimeBudget
from responder_lambda.ai.provider import ProviderConfigurationError
from responder_lambda.ai.resilience import (
    FAILURE_INVALID_OUTPUT,
    FAILURE_NOT_CONFIGURED,
    FAILURE_OUT_OF_TIME,
    FAILURE_PERMANENT,
    FAILURE_RETRIES_EXHAUSTED,
    Outcome,
    RetryPolicy,
    backoff_delay,
    call_with_resilience,
)

SECRET = "hunter2"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Harness:
    """Fake clock, fake sleep and a scripted operation. Nothing waits for real."""

    def __init__(self, script, *, total=60.0, reserve=5.0, **policy):
        self.clock = FakeClock()
        self.sleeps: list[float] = []
        self.calls: list[tuple[float, bool]] = []
        self.script = iter(script)
        self.budget = TimeBudget.from_remaining_seconds(
            total, reserve_seconds=reserve, clock=self.clock
        )
        self.policy = RetryPolicy(**policy)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.clock.now += seconds

    def operation(self, *, timeout, repair):
        self.calls.append((timeout, repair))
        item = next(self.script)

        if isinstance(item, BaseException):
            raise item

        return item

    def run(self, jitter=lambda: 1.0):
        return call_with_resilience(
            self.operation,
            policy=self.policy,
            budget=self.budget,
            sleep=self.sleep,
            jitter=jitter,
        )


def _response(status):
    return httpx.Response(status, request=httpx.Request("POST", "https://x.test"))


def rate_limited():
    return openai.RateLimitError(f"secret {SECRET}", response=_response(429), body=None)


def server_error():
    return openai.InternalServerError(
        f"secret {SECRET}", response=_response(500), body=None
    )


def unauthorized():
    return openai.AuthenticationError(
        f"secret {SECRET}", response=_response(401), body=None
    )


def invalid_output():
    class Model(BaseModel):
        x: int

    try:
        Model(x="not a number")  # type: ignore[arg-type]
    except ValidationError as error:
        return error

    raise AssertionError("expected a validation error")


# --- RetryPolicy ------------------------------------------------------------


def test_policy_defaults_match_the_agreed_values():
    policy = RetryPolicy()

    assert policy.max_attempts == 3
    assert policy.base_delay_seconds == 1.0
    assert policy.max_delay_seconds == 8.0
    assert policy.attempt_timeout_seconds == 15.0
    assert policy.min_attempt_seconds == 1.0


def test_policy_is_immutable():
    with pytest.raises(AttributeError):
        RetryPolicy().max_attempts = 9  # type: ignore[misc]


@pytest.mark.parametrize(
    "field, value",
    [
        ("max_attempts", 0),
        ("max_attempts", -1),
        ("base_delay_seconds", -1),
        ("base_delay_seconds", math.nan),
        ("base_delay_seconds", math.inf),
        ("max_delay_seconds", math.inf),
        ("max_delay_seconds", math.nan),
        ("attempt_timeout_seconds", 0),
        ("attempt_timeout_seconds", -1),
        ("attempt_timeout_seconds", math.inf),
        ("min_attempt_seconds", 0),
        ("min_attempt_seconds", -1),
        ("min_attempt_seconds", math.nan),
    ],
)
def test_invalid_policy_values_are_rejected(field, value):
    with pytest.raises(ValueError):
        RetryPolicy(**{field: value})


def test_min_attempt_cannot_exceed_attempt_timeout():
    with pytest.raises(ValueError, match="min_attempt_seconds"):
        RetryPolicy(min_attempt_seconds=20, attempt_timeout_seconds=15)


def test_max_delay_cannot_be_below_base_delay():
    with pytest.raises(ValueError, match="max_delay_seconds"):
        RetryPolicy(base_delay_seconds=5, max_delay_seconds=2)


def test_zero_delays_are_allowed():
    policy = RetryPolicy(base_delay_seconds=0, max_delay_seconds=0)

    assert policy.base_delay_seconds == 0


# --- backoff_delay ----------------------------------------------------------


def test_backoff_doubles_then_caps_with_full_jitter_value():
    policy = RetryPolicy(max_attempts=10)

    delays = [backoff_delay(n, policy, lambda: 1.0) for n in range(1, 7)]

    assert delays == [1, 2, 4, 8, 8, 8]


def test_jitter_zero_halves_the_delay():
    assert backoff_delay(3, RetryPolicy(), lambda: 0.0) == 2.0


def test_jitter_midpoint():
    assert backoff_delay(2, RetryPolicy(), lambda: 0.5) == pytest.approx(1.5)


def test_jitter_stays_within_half_and_full_delay():
    policy = RetryPolicy()

    for jitter in (0.0, 0.1, 0.5, 0.9, 0.999):
        delay = backoff_delay(2, policy, lambda jitter=jitter: jitter)

        assert 1.0 <= delay <= 2.0


# --- success and transient errors ------------------------------------------


def test_success_on_first_attempt():
    harness = Harness(["report"])

    outcome = harness.run()

    assert outcome == Outcome("report", None, 1)
    assert outcome.ok is True
    assert harness.sleeps == []


def test_a_falsy_value_is_still_a_success():
    harness = Harness([0])

    outcome = harness.run()

    assert outcome.ok is True
    assert outcome.value == 0


def test_transient_errors_are_retried_with_backoff():
    harness = Harness([rate_limited(), server_error(), "report"])

    outcome = harness.run()

    assert outcome == Outcome("report", None, 3)
    assert harness.sleeps == [1.0, 2.0]


def test_jitter_function_is_used_for_the_delay():
    harness = Harness([rate_limited(), "report"])

    harness.run(jitter=lambda: 0.0)

    assert harness.sleeps == [0.5]


def test_retries_are_exhausted_after_max_attempts():
    harness = Harness([rate_limited()] * 3)

    outcome = harness.run()

    assert outcome.ok is False
    assert outcome.value is None
    assert outcome.failure == f"{FAILURE_RETRIES_EXHAUSTED}:RateLimitError"
    assert outcome.attempts == 3
    assert len(harness.calls) == 3


def test_no_sleep_after_the_final_attempt():
    harness = Harness([rate_limited()] * 3)

    harness.run()

    assert harness.sleeps == [1.0, 2.0]


def test_max_attempts_is_respected():
    harness = Harness([rate_limited()] * 5, max_attempts=2)

    outcome = harness.run()

    assert outcome.attempts == 2
    assert len(harness.calls) == 2


def test_single_attempt_policy_never_sleeps():
    harness = Harness([rate_limited()], max_attempts=1)

    outcome = harness.run()

    assert outcome.failure == f"{FAILURE_RETRIES_EXHAUSTED}:RateLimitError"
    assert harness.sleeps == []


# --- permanent, not configured, unknown -------------------------------------


def test_permanent_error_stops_immediately():
    harness = Harness([unauthorized(), "report"])

    outcome = harness.run()

    assert outcome.failure == f"{FAILURE_PERMANENT}:AuthenticationError"
    assert outcome.attempts == 1
    assert harness.sleeps == []


def test_not_configured_stops_immediately():
    harness = Harness([ProviderConfigurationError("no key"), "report"])

    outcome = harness.run()

    assert outcome == Outcome(None, FAILURE_NOT_CONFIGURED, 1)


def test_unknown_exception_is_treated_as_permanent():
    harness = Harness([RuntimeError(SECRET), "report"])

    outcome = harness.run()

    assert outcome.failure == f"{FAILURE_PERMANENT}:RuntimeError"
    assert len(harness.calls) == 1


def test_base_exceptions_are_not_swallowed():
    harness = Harness([KeyboardInterrupt()])

    with pytest.raises(KeyboardInterrupt):
        harness.run()


# --- invalid output and repair ---------------------------------------------


def test_invalid_output_gets_one_repair_attempt_without_waiting():
    harness = Harness([invalid_output(), "report"])

    outcome = harness.run()

    assert outcome == Outcome("report", None, 2)
    assert harness.calls == [(15.0, False), (15.0, True)]
    assert harness.sleeps == []


def test_second_invalid_output_stops_with_invalid_output():
    harness = Harness([invalid_output(), invalid_output(), "report"])

    outcome = harness.run()

    assert outcome == Outcome(None, FAILURE_INVALID_OUTPUT, 2)
    assert len(harness.calls) == 2


def test_repair_flag_stays_on_for_later_transient_retries():
    harness = Harness([invalid_output(), rate_limited(), "report"])

    outcome = harness.run()

    assert outcome.ok is True
    assert [repair for _, repair in harness.calls] == [False, True, True]


def test_repair_uses_an_attempt_from_the_same_allowance():
    harness = Harness([rate_limited(), rate_limited(), invalid_output(), "report"])

    outcome = harness.run()

    assert outcome.ok is False
    assert outcome.attempts == 3
    assert len(harness.calls) == 3


def test_transient_error_after_a_repair_still_backs_off():
    harness = Harness([invalid_output(), rate_limited(), "report"])

    harness.run()

    assert harness.sleeps == [2.0]  # the retry counter is the attempt number


# --- time budget ------------------------------------------------------------


def test_no_attempt_when_budget_is_already_spent():
    harness = Harness(["report"], total=4.0, reserve=5.0)

    outcome = harness.run()

    assert outcome == Outcome(None, f"{FAILURE_OUT_OF_TIME}:UNKNOWN", 0)
    assert harness.calls == []


def test_attempt_timeout_is_capped_by_available_time():
    harness = Harness(["report"], total=12.0, reserve=5.0)

    harness.run()

    assert harness.calls == [(7.0, False)]


def test_attempt_timeout_uses_policy_value_when_time_is_plentiful():
    harness = Harness(["report"], attempt_timeout_seconds=9.0)

    harness.run()

    assert harness.calls == [(9.0, False)]


def test_timeouts_shrink_as_time_is_spent():
    harness = Harness([rate_limited(), rate_limited(), rate_limited()], total=8.0)

    harness.run()

    assert harness.calls[0][0] == 3.0
    assert harness.calls[1][0] == 2.0


def test_stops_when_the_wait_plus_a_useful_attempt_will_not_fit():
    # available is 3 s. After the first failure the wait is 1 s, so 2 s remain: fits.
    # After the second failure the wait is 2 s and only 2 s remain: no room to try.
    harness = Harness([rate_limited()] * 3, total=8.0)

    outcome = harness.run()

    assert outcome == Outcome(None, f"{FAILURE_OUT_OF_TIME}:RateLimitError", 2)
    assert harness.sleeps == [1.0]


def test_wait_that_exactly_fits_is_allowed():
    # available 3 s, delay 1 s, minimum attempt 1 s -> 2 s needed, 3 s available.
    harness = Harness([rate_limited(), "report"], total=8.0)

    assert harness.run().ok is True


def test_wait_boundary_is_inclusive():
    # available 2 s, wait 1 s plus 1 s minimum attempt is exactly 2 s.
    harness = Harness([rate_limited(), "report"], total=7.0)

    assert harness.run().ok is True


def test_one_second_too_short_stops_before_sleeping():
    harness = Harness([rate_limited(), "report"], total=6.9)

    outcome = harness.run()

    assert outcome.failure == f"{FAILURE_OUT_OF_TIME}:RateLimitError"
    assert harness.sleeps == []


def test_slow_failing_attempt_consumes_the_budget():
    class SlowHarness(Harness):
        def operation(self, *, timeout, repair):
            self.clock.now += 20  # the call itself used up the time
            return super().operation(timeout=timeout, repair=repair)

    harness = SlowHarness([rate_limited(), "report"], total=22.0, reserve=5.0)

    outcome = harness.run()

    assert outcome.failure == f"{FAILURE_OUT_OF_TIME}:RateLimitError"
    assert outcome.attempts == 1


def test_out_of_time_before_a_repair_attempt():
    class SlowHarness(Harness):
        def operation(self, *, timeout, repair):
            self.clock.now += 20
            return super().operation(timeout=timeout, repair=repair)

    harness = SlowHarness([invalid_output(), "report"], total=22.0, reserve=5.0)

    outcome = harness.run()

    assert outcome.failure == f"{FAILURE_OUT_OF_TIME}:ValidationError"
    assert outcome.attempts == 1


def test_unbounded_budget_never_runs_out_of_time():
    harness = Harness([rate_limited(), "report"])
    harness.budget = TimeBudget.unbounded(clock=harness.clock)

    assert harness.run().ok is True


# --- secrecy ----------------------------------------------------------------


def test_failure_codes_never_contain_exception_text():
    for error in (rate_limited(), unauthorized(), RuntimeError(SECRET)):
        harness = Harness([error] * 3)

        outcome = harness.run()

        assert SECRET not in repr(outcome)


def test_logs_contain_attempt_details_but_never_exception_text(caplog):
    harness = Harness([rate_limited(), unauthorized()])

    with caplog.at_level(logging.DEBUG):
        harness.run()

    assert SECRET not in caplog.text
    assert not any(SECRET in str(vars(record)) for record in caplog.records)

    first, second = caplog.records
    assert (first.attempt, first.kind, first.error_type) == (
        1,
        "transient",
        "RateLimitError",
    )
    assert (second.attempt, second.kind, second.error_type) == (
        2,
        "permanent",
        "AuthenticationError",
    )


def test_operation_receives_keyword_arguments_only():
    received = []

    def operation(*args, **kwargs):
        received.append((args, kwargs))
        return "report"

    call_with_resilience(
        operation,
        policy=RetryPolicy(),
        budget=TimeBudget.unbounded(),
    )

    assert received == [((), {"timeout": 15.0, "repair": False})]


def test_production_defaults_are_real_sleep_and_random_jitter():
    """Tests inject fakes, so pin what production uses when nothing is injected."""
    import inspect
    import random
    import time

    parameters = inspect.signature(call_with_resilience).parameters

    assert parameters["sleep"].default is time.sleep
    assert parameters["jitter"].default is random.random
