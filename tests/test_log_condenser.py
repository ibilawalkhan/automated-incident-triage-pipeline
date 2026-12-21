import sys
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "src" / "responder_lambda"),
)

from evidence.condenser import condense_logs, normalize_log


def test_normalizes_numeric_identifiers():
    first = normalize_log("Request 123 failed")
    second = normalize_log("Request 456 failed")

    assert first == second


def test_condenses_repeated_messages():
    events = [
        {"message": "Request 123 failed", "timestamp": "2026-11-11T06:48:00Z"},
        {"message": "Request 456 failed", "timestamp": "2026-11-11T06:48:01Z"},
        {"message": "Database unavailable", "timestamp": "2026-11-11T06:48:02Z"},
    ]

    result = condense_logs(events)

    assert len(result) == 2
    assert result[0]["count"] == 2
    assert result[1]["count"] == 1


def test_preserves_one_example():
    events = [
        {"message": "Connection failed 123", "timestamp": "2026-11-11"},
        {"message": "Connection failed 456", "timestamp": "2026-11-12"},
    ]

    result = condense_logs(events)

    assert result[0]["message"] == "Connection failed 123"


def test_empty_logs():
    assert condense_logs([]) == []


def test_ignores_invalid_log_messages():
    events = [
        {"message": None},
        {"message": "Valid message"},
    ]

    result = condense_logs(events)

    assert len(result) == 1


def test_rejects_invalid_size_limit():
    try:
        condense_logs([], max_total_bytes=0)
        assert False, "Expected ValueError"
    except ValueError:
        pass
