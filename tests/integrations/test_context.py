import json
from pathlib import Path

import pytest

from responder_lambda.integrations.context import (
    KEY_LENGTH,
    build_incident_context,
    compute_incident_key,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "cloudwatch_alarm.json"


@pytest.fixture
def event():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


# --- incident key ---------------------------------------------------------------


def test_key_is_a_short_hex_string(event):
    key = compute_incident_key(event)

    assert len(key) == KEY_LENGTH == 16
    assert all(c in "0123456789abcdef" for c in key)


def test_the_same_event_always_gives_the_same_key(event):
    assert compute_incident_key(event) == compute_incident_key(
        json.loads(json.dumps(event))
    )


def test_irrelevant_fields_do_not_change_the_key(event):
    other = json.loads(json.dumps(event))
    other["id"] = "a-different-event-id"
    other["detail"]["state"]["reason"] = "A different reason"

    assert compute_incident_key(other) == compute_incident_key(event)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e["detail"].__setitem__("alarmName", "another-alarm"),
        lambda e: e.__setitem__("region", "us-east-1"),
        lambda e: e.__setitem__("time", "2026-11-11T07:00:00Z"),
    ],
)
def test_a_different_alarm_region_or_time_gives_a_different_key(event, mutate):
    other = json.loads(json.dumps(event))
    mutate(other)

    assert compute_incident_key(other) != compute_incident_key(event)


def test_the_state_timestamp_is_preferred_over_the_event_time(event):
    with_state_time = json.loads(json.dumps(event))
    with_state_time["detail"]["state"]["timestamp"] = "2026-11-11T06:49:00.000+0000"

    assert compute_incident_key(with_state_time) != compute_incident_key(event)


def test_field_boundaries_cannot_be_confused(event):
    a = json.loads(json.dumps(event))
    b = json.loads(json.dumps(event))
    a["region"], a["detail"]["alarmName"] = "ab", "c"
    b["region"], b["detail"]["alarmName"] = "a", "bc"

    assert compute_incident_key(a) != compute_incident_key(b)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e["detail"].pop("alarmName"),
        lambda e: e["detail"].__setitem__("alarmName", ""),
        lambda e: e.pop("region"),
        lambda e: e.pop("time"),
        lambda e: e.__setitem__("time", 5),
        lambda e: e.pop("detail"),
    ],
)
def test_missing_fields_raise_instead_of_guessing(event, mutate):
    mutate(event)

    with pytest.raises(ValueError, match="incident key"):
        compute_incident_key(event)


@pytest.mark.parametrize("value", [None, [], "x", 5])
def test_a_non_dict_event_raises(value):
    with pytest.raises(ValueError):
        compute_incident_key(value)


# --- context --------------------------------------------------------------------


def test_context_for_an_ai_report(event):
    context = build_incident_context({"analysis_mode": "ai", "error": None}, event)

    assert context.alarm_name == "incident-triage-lambda-error-alarm"
    assert context.region == "ap-southeast-2"
    assert context.analysis_mode == "ai"
    assert context.error_code is None
    assert context.incident_key == compute_incident_key(event)


def test_context_for_a_fallback_keeps_a_safe_error_code(event):
    context = build_incident_context(
        {"analysis_mode": "fallback", "error": "ANALYSIS_FAILED:NOT_CONFIGURED"}, event
    )

    assert context.analysis_mode == "fallback"
    assert context.error_code == "ANALYSIS_FAILED:NOT_CONFIGURED"


def test_a_hostile_error_code_is_reduced_to_safe_characters(event):
    context = build_incident_context(
        {"error": "X <!channel> password=hunter2\n" + "y" * 500}, event
    )

    assert set(context.error_code) <= set(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_:"
    )
    assert len(context.error_code) <= 100


def test_a_hostile_alarm_name_is_cleaned_and_limited(event):
    event["detail"]["alarmName"] = "alarm\n<!channel> password=hunter2 " + "z" * 500

    context = build_incident_context({}, event)

    assert "\n" not in context.alarm_name
    assert "hunter2" not in context.alarm_name
    assert len(context.alarm_name) <= 100


def test_a_missing_analysis_mode_is_marked_unknown(event):
    assert build_incident_context({}, event).analysis_mode == "unknown"


def test_context_is_immutable(event):
    context = build_incident_context({}, event)

    with pytest.raises(AttributeError):
        context.alarm_name = "x"  # type: ignore[misc]
