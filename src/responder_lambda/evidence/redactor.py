import re

PATTERNS = [
    # AWS access keys
    (
        re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
        "[REDACTED_AWS_KEY]",
    ),
    # OpenAI API keys
    (
        re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
        "[REDACTED_OPENAI_KEY]",
    ),
    # GitHub tokens
    (
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
        "[REDACTED_GITHUB_TOKEN]",
    ),
    # Slack tokens
    (
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
        "[REDACTED_SLACK_TOKEN]",
    ),
    # Bearer credentials
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+"),
        r"\1[REDACTED]",
    ),
    # Passwords, API keys, secrets and tokens in assignments
    (
        re.compile(
            r"""(?i)\b(api[_-]?key|client[_-]?secret|secret|password|"""
            r"""access[_-]?token|auth[_-]?token|token)\b"""
            r"""(\s*[:=]\s*)(["']?)(?!\[REDACTED)[^\s,;'"`]+"""
        ),
        r"\1\2[REDACTED]",
    ),
    # JWT-like credentials
    (
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\." r"[A-Za-z0-9_-]{10,}\." r"[A-Za-z0-9_-]{10,}\b"
        ),
        "[REDACTED_JWT]",
    ),
    # AWS secret credentials
    (
        re.compile(
            r"(?i)\b(?:aws[_-]?secret[_-]?access[_-]?key|"
            r"secret[_-]?access[_-]?key|aws[_-]?session[_-]?token)"
            r"(\s*[:=]\s*)([^\s,;]+)"
        ),
        r"\1[REDACTED]",
    ),
    # Private keys
    (
        re.compile(
            r"-----BEGIN ([A-Z ]*PRIVATE KEY)-----.*?" r"-----END \1-----",
            re.DOTALL,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
]


def redact_text(value: str) -> str:
    """Mask recognizable credentials before external analysis."""

    if not isinstance(value, str):
        raise TypeError("Redaction input must be a string")

    result = value

    for pattern, replacement in PATTERNS:
        result = pattern.sub(replacement, result)

    return result
