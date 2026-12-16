import dataclasses
import math

import pytest

from responder_lambda.ai.budget import TimeBudget


class FakeClock:
    """A clock driven by hand, so tests never sleep."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeContext:
    def __init__(self, millis) -> None:
        self.millis = millis

    def get_remaining_time_in_millis(self):
        return self.millis


@pytest.fixture
def clock():
    return FakeClock()


# --- construction -----------------------------------------------------------


@pytest.mark.parametrize("bad", [-1, -0.001, math.inf, -math.inf, math.nan])
def test_invalid_reserve_is_rejected(bad, clock):
    with pytest.raises(ValueError):
        TimeBudget(deadline=1030.0, reserve_seconds=bad, clock=clock)


def test_zero_reserve_is_allowed(clock):
    assert TimeBudget(deadline=1030.0, reserve_seconds=0, clock=clock).available() == 30


def test_budget_is_immutable(clock):
    budget = TimeBudget(deadline=1030.0, clock=clock)

    with pytest.raises(dataclasses.FrozenInstanceError):
        budget.deadline = 5.0  # type: ignore[misc]


def test_default_clock_is_monotonic():
    import time

    assert TimeBudget(deadline=None).clock is time.monotonic


# --- remaining / available --------------------------------------------------


def test_remaining_and_available_with_reserve(clock):
    budget = TimeBudget.from_remaining_seconds(30, reserve_seconds=5, clock=clock)

    assert budget.remaining() == 30
    assert budget.available() == 25


def test_time_passing_reduces_budget(clock):
    budget = TimeBudget.from_remaining_seconds(30, reserve_seconds=5, clock=clock)

    clock.advance(12)

    assert budget.remaining() == 18
    assert budget.available() == 13


def test_overrun_is_floored_at_zero(clock):
    budget = TimeBudget.from_remaining_seconds(30, reserve_seconds=5, clock=clock)

    clock.advance(100)

    assert budget.remaining() == 0.0
    assert budget.available() == 0.0


def test_reserve_larger_than_remaining_gives_zero_available(clock):
    budget = TimeBudget.from_remaining_seconds(3, reserve_seconds=5, clock=clock)

    assert budget.remaining() == 3
    assert budget.available() == 0.0


def test_unbounded_budget_is_infinite(clock):
    budget = TimeBudget.unbounded(clock=clock)

    clock.advance(10_000)

    assert budget.remaining() == math.inf
    assert budget.available() == math.inf


def test_unbounded_budget_still_subtracts_nothing_finite_from_infinity():
    assert TimeBudget.unbounded(reserve_seconds=5).available() == math.inf


# --- can_start --------------------------------------------------------------


def test_can_start_boundary_is_inclusive(clock):
    budget = TimeBudget.from_remaining_seconds(30, reserve_seconds=5, clock=clock)

    assert budget.can_start(25) is True
    assert budget.can_start(25.01) is False
    assert budget.can_start(10) is True


def test_can_start_false_after_overrun(clock):
    budget = TimeBudget.from_remaining_seconds(30, reserve_seconds=5, clock=clock)

    clock.advance(100)

    assert budget.can_start(0.001) is False


def test_can_start_always_true_when_unbounded():
    assert TimeBudget.unbounded().can_start(10**9) is True


def test_zero_seconds_always_fits_so_callers_must_ask_for_a_positive_minimum(clock):
    """Pins a contract: can_start(0) is True even with no time left.

    The retry loop must therefore always ask for a positive attempt length.
    """
    budget = TimeBudget.from_remaining_seconds(1, reserve_seconds=5, clock=clock)

    assert budget.available() == 0.0
    assert budget.can_start(0) is True
    assert budget.can_start(0.001) is False


# --- attempt_timeout --------------------------------------------------------


def test_attempt_timeout_is_capped_by_available(clock):
    budget = TimeBudget.from_remaining_seconds(30, reserve_seconds=5, clock=clock)

    assert budget.attempt_timeout(40) == 25
    assert budget.attempt_timeout(15) == 15


def test_attempt_timeout_shrinks_as_time_passes(clock):
    budget = TimeBudget.from_remaining_seconds(30, reserve_seconds=5, clock=clock)

    clock.advance(12)

    assert budget.attempt_timeout(15) == 13


def test_attempt_timeout_is_zero_when_nothing_is_available(clock):
    budget = TimeBudget.from_remaining_seconds(2, reserve_seconds=5, clock=clock)

    assert budget.attempt_timeout(15) == 0.0


def test_attempt_timeout_unbounded_returns_request_unchanged():
    assert TimeBudget.unbounded().attempt_timeout(15) == 15


# --- from_remaining_seconds -------------------------------------------------


@pytest.mark.parametrize("bad", [-5, -0.001, math.nan])
def test_negative_or_nan_remaining_means_no_time(bad, clock):
    budget = TimeBudget.from_remaining_seconds(bad, reserve_seconds=1, clock=clock)

    assert budget.deadline == clock.now
    assert budget.remaining() == 0.0
    assert budget.available() == 0.0


def test_deadline_is_measured_from_the_clock(clock):
    budget = TimeBudget.from_remaining_seconds(30, clock=clock)

    assert budget.deadline == 1030.0
    assert budget.clock is clock


def test_from_remaining_seconds_passes_reserve_through(clock):
    budget = TimeBudget.from_remaining_seconds(30, reserve_seconds=7, clock=clock)

    assert budget.reserve_seconds == 7


def test_from_remaining_seconds_rejects_bad_reserve(clock):
    with pytest.raises(ValueError):
        TimeBudget.from_remaining_seconds(30, reserve_seconds=-1, clock=clock)


# --- from_lambda_context ----------------------------------------------------


def test_context_millis_are_converted_to_seconds(clock):
    budget = TimeBudget.from_lambda_context(
        FakeContext(29_000), reserve_seconds=5, clock=clock
    )

    assert budget.remaining() == 29
    assert budget.available() == 24
    assert budget.clock is clock


def test_context_remaining_time_is_read_once(clock):
    context = FakeContext(29_000)
    budget = TimeBudget.from_lambda_context(context, clock=clock)

    context.millis = 1  # later changes must not matter: the deadline is fixed

    assert budget.remaining() == 29


def test_none_context_is_unbounded(clock):
    budget = TimeBudget.from_lambda_context(None, reserve_seconds=5, clock=clock)

    assert budget.deadline is None
    assert budget.remaining() == math.inf
    assert budget.reserve_seconds == 5
    assert budget.clock is clock


@pytest.mark.parametrize("bad", [-1000, float("nan")])
def test_bad_context_millis_mean_no_time(bad, clock):
    budget = TimeBudget.from_lambda_context(FakeContext(bad), clock=clock)

    assert budget.available() == 0.0


@pytest.mark.parametrize("bad", [object(), {}, "context", 5])
def test_context_without_method_is_a_type_error(bad):
    with pytest.raises(TypeError, match="must provide"):
        TimeBudget.from_lambda_context(bad)


def test_context_with_non_callable_attribute_is_a_type_error():
    class Weird:
        get_remaining_time_in_millis = 5

    # Match our own message: calling the int 5 would also raise a TypeError.
    with pytest.raises(TypeError, match="must provide"):
        TimeBudget.from_lambda_context(Weird())


def test_context_reserve_larger_than_remaining_gives_zero(clock):
    budget = TimeBudget.from_lambda_context(
        FakeContext(1_500), reserve_seconds=5, clock=clock
    )

    assert budget.available() == 0.0
