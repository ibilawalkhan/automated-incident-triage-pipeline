import json
import re
from collections import OrderedDict

NORMALIZATION_PATTERNS = [
    # ISO timestamps
    re.compile(
        r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}"
        r"(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
    ),
    # UUIDs
    re.compile(
        r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{12}\b"
    ),
    # Long hexadecimal identifiers
    re.compile(r"\b[0-9a-fA-F]{16,}\b"),
    # Numeric values
    re.compile(r"\b\d+(?:\.\d+)?\b"),
]


def normalize_log(message: str) -> str:
    """Create a signature so repeated log events can be grouped."""

    signature = message

    for pattern in NORMALIZATION_PATTERNS:
        signature = pattern.sub("<VALUE>", signature)

    return signature


def condense_logs(
    events: list[dict],
    max_total_bytes: int = 16_000,
) -> list[dict]:
    """Keep one representative example per repeated log signature."""

    if max_total_bytes <= 0:
        raise ValueError("max_total_bytes must be positive")

    grouped = OrderedDict()

    for event in events:
        message = event.get("message", "")

        if not isinstance(message, str):
            continue

        signature = normalize_log(message)

        if signature not in grouped:
            grouped[signature] = {
                "signature": signature,
                "message": message,
                "count": 0,
                "timestamp": event.get("timestamp"),
            }

        grouped[signature]["count"] += 1

    condensed = []
    total_bytes = 0

    for item in grouped.values():
        item_size = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))

        if total_bytes + item_size > max_total_bytes:
            break

        condensed.append(item)
        total_bytes += item_size

    return condensed
