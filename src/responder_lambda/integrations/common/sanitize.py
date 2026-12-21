import re

from responder_lambda.evidence.redactor import redact_text

ELLIPSIS = "..."

# Control characters except tab (\x09) and newline (\x0a).
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(value: object, max_length: int, *, single_line: bool = False) -> str:
    """Prepare report text for an outside system.

    Redaction runs again here as a last defence, even though the model only saw
    redacted evidence. Control characters are removed and the length is capped.
    """

    if max_length < len(ELLIPSIS) + 1:
        raise ValueError("max_length is too small")

    text = redact_text("" if value is None else str(value))
    text = _CONTROL_CHARACTERS.sub("", text)

    if single_line:
        text = " ".join(text.split())
    else:
        text = "\n".join(line.rstrip() for line in text.splitlines()).strip()

    if len(text) > max_length:
        text = text[: max_length - len(ELLIPSIS)].rstrip() + ELLIPSIS

    return text


def slack_escape(text: str) -> str:
    """Escape the three characters Slack treats as control characters.

    This stops text from creating mentions such as <!channel> or links.
    """

    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_text(value: object, max_length: int, *, single_line: bool = False) -> str:
    return slack_escape(clean_text(value, max_length, single_line=single_line))
