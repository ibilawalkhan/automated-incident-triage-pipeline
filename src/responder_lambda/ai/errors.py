from enum import StrEnum

import openai
from langchain_core.exceptions import ModelError, OutputParserException
from pydantic import ValidationError

from responder_lambda.ai.provider import ProviderConfigurationError


class ErrorKind(StrEnum):
    """How the workflow should react to a failed model call."""

    TRANSIENT = "transient"  # Retry with backoff.
    PERMANENT = "permanent"  # Never retry. Use the fallback.
    INVALID_OUTPUT = "invalid_output"  # One repair attempt is allowed.
    NOT_CONFIGURED = "not_configured"  # Credentials are missing. Use the fallback.


# HTTP statuses the OpenAI SDK itself treats as worth retrying.
TRANSIENT_STATUS_CODES = frozenset({408, 409, 429})

# Provider error codes that look retryable but cannot be fixed by waiting.
PERMANENT_ERROR_CODES = frozenset({"insufficient_quota"})


def classify_error(error: BaseException) -> ErrorKind:
    """Decide whether a failed model call is worth retrying.

    The LangChain ModelError rule is provider-neutral and covers ChatOpenAI,
    which wraps SDK errors into classes that inherit from both. The raw OpenAI
    rules are a safety net for call paths that do not wrap. Unknown errors are
    treated as permanent so they are never retried blindly.
    """

    if isinstance(error, ProviderConfigurationError):
        return ErrorKind.NOT_CONFIGURED

    # Exhausted billing arrives as HTTP 429, which looks like a rate limit.
    code = getattr(error, "code", None)

    if isinstance(code, str) and code in PERMANENT_ERROR_CODES:
        return ErrorKind.PERMANENT

    if isinstance(error, ModelError):
        if getattr(error, "is_retryable", False) is True:
            return ErrorKind.TRANSIENT

        return ErrorKind.PERMANENT

    if isinstance(error, ValidationError | OutputParserException):
        return ErrorKind.INVALID_OUTPUT

    if isinstance(error, openai.APIStatusError):
        if error.status_code in TRANSIENT_STATUS_CODES or error.status_code >= 500:
            return ErrorKind.TRANSIENT

        return ErrorKind.PERMANENT

    # APITimeoutError is a subclass of APIConnectionError.
    if isinstance(error, openai.APIConnectionError):
        return ErrorKind.TRANSIENT

    if isinstance(error, TimeoutError | ConnectionError):
        return ErrorKind.TRANSIENT

    return ErrorKind.PERMANENT
