import httpx
import openai
import pytest
from langchain_core.exceptions import (
    ContextOverflowError,
    ModelAPIError,
    ModelAuthenticationError,
    ModelError,
    ModelRateLimitError,
    ModelRefusalError,
    ModelTimeoutError,
    OutputParserException,
)
from langchain_openai import ChatOpenAI
from langchain_openai.chat_models.base import (
    OpenAIAuthenticationError,
    OpenAIContextOverflowError,
    OpenAIRateLimitError,
    OpenAITimeoutError,
)
from pydantic import ValidationError

from responder_lambda.ai.errors import ErrorKind, classify_error
from responder_lambda.ai.provider import ProviderConfigurationError
from responder_lambda.ai.schemas import IncidentReport

REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def response(status_code: int) -> httpx.Response:
    return httpx.Response(status_code, request=REQUEST)


def raw_status_error(cls, status_code, body=None):
    return cls("message", response=response(status_code), body=body)


def make_validation_error() -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        IncidentReport.model_validate({"severity": "P9"})

    return caught.value


# --- Configuration -----------------------------------------------------------


def test_missing_credentials_are_not_configured():
    error = ProviderConfigurationError("OPENAI_API_KEY is required")

    assert classify_error(error) is ErrorKind.NOT_CONFIGURED


def test_error_kinds_are_the_expected_set():
    assert {kind.value for kind in ErrorKind} == {
        "transient",
        "permanent",
        "invalid_output",
        "not_configured",
    }


# --- Transient: retry with backoff ------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            OpenAIRateLimitError(
                "m", response=response(429), body={"code": "rate_limit_exceeded"}
            ),
            id="wrapped-429-rate-limit",
        ),
        pytest.param(OpenAITimeoutError(REQUEST), id="wrapped-timeout"),
        pytest.param(ModelRateLimitError("x"), id="neutral-rate-limit"),
        pytest.param(ModelAPIError("x"), id="neutral-server-error"),
        pytest.param(ModelTimeoutError("x"), id="neutral-timeout"),
        pytest.param(raw_status_error(openai.InternalServerError, 500), id="raw-500"),
        pytest.param(raw_status_error(openai.APIStatusError, 503), id="raw-503"),
        pytest.param(raw_status_error(openai.APIStatusError, 599), id="raw-599"),
        pytest.param(raw_status_error(openai.APIStatusError, 408), id="raw-408"),
        pytest.param(raw_status_error(openai.APIStatusError, 409), id="raw-409"),
        pytest.param(raw_status_error(openai.RateLimitError, 429), id="raw-429"),
        pytest.param(openai.APIConnectionError(request=REQUEST), id="raw-connection"),
        pytest.param(openai.APITimeoutError(request=REQUEST), id="raw-timeout"),
        pytest.param(TimeoutError(), id="builtin-timeout"),
        pytest.param(ConnectionError(), id="builtin-connection"),
        pytest.param(ConnectionResetError(), id="builtin-connection-reset"),
        pytest.param(BrokenPipeError(), id="builtin-broken-pipe"),
    ],
)
def test_transient_errors_are_retryable(error):
    assert classify_error(error) is ErrorKind.TRANSIENT


# --- Permanent: never retry --------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            OpenAIAuthenticationError("m", response=response(401), body=None),
            id="wrapped-401",
        ),
        pytest.param(
            OpenAIContextOverflowError("m", response=response(400), body=None),
            id="wrapped-context-overflow",
        ),
        pytest.param(ModelAuthenticationError("x"), id="neutral-auth"),
        pytest.param(ContextOverflowError("x"), id="neutral-context-overflow"),
        pytest.param(ModelRefusalError("x"), id="neutral-refusal"),
        pytest.param(ModelError("x"), id="neutral-base"),
        pytest.param(raw_status_error(openai.AuthenticationError, 401), id="raw-401"),
        pytest.param(raw_status_error(openai.PermissionDeniedError, 403), id="raw-403"),
        pytest.param(raw_status_error(openai.BadRequestError, 400), id="raw-400"),
        pytest.param(raw_status_error(openai.NotFoundError, 404), id="raw-404"),
        pytest.param(raw_status_error(openai.APIStatusError, 422), id="raw-422"),
        pytest.param(raw_status_error(openai.APIStatusError, 499), id="raw-499"),
        pytest.param(RuntimeError("unknown"), id="unknown-runtime"),
        pytest.param(ValueError("unknown"), id="unknown-value"),
        pytest.param(KeyError("unknown"), id="unknown-key"),
        pytest.param(OSError("disk"), id="plain-os-error"),
        pytest.param(KeyboardInterrupt(), id="keyboard-interrupt"),
        pytest.param(SystemExit(1), id="system-exit"),
    ],
)
def test_permanent_errors_are_never_retried(error):
    assert classify_error(error) is ErrorKind.PERMANENT


# --- Exhausted quota looks like a rate limit but cannot be retried -----------


def quota_body():
    return {"code": "insufficient_quota", "message": "billing"}


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            OpenAIRateLimitError("m", response=response(429), body=quota_body()),
            id="wrapped",
        ),
        pytest.param(
            raw_status_error(openai.RateLimitError, 429, quota_body()),
            id="raw",
        ),
    ],
)
def test_exhausted_quota_is_permanent_even_though_it_is_a_429(error):
    assert classify_error(error) is ErrorKind.PERMANENT


def test_a_429_without_a_quota_code_is_still_transient():
    error = raw_status_error(openai.RateLimitError, 429, None)

    assert classify_error(error) is ErrorKind.TRANSIENT


@pytest.mark.parametrize("weird_code", [["insufficient_quota"], {"a": 1}, 429, None])
def test_non_string_error_codes_cannot_crash_the_classifier(weird_code):
    error = OpenAIRateLimitError(
        "m",
        response=response(429),
        body={"code": weird_code, "message": "x"},
    )

    assert classify_error(error) is ErrorKind.TRANSIENT


@pytest.mark.parametrize("unhashable_code", [["insufficient_quota"], {"a": 1}, {1, 2}])
def test_other_providers_unhashable_codes_cannot_crash_the_classifier(unhashable_code):
    """The OpenAI SDK stringifies codes, but another provider's errors may not."""

    class PlainError(Exception):
        code = unhashable_code

    class RetryableProviderError(ModelError):
        is_retryable = True
        code = unhashable_code

    assert classify_error(PlainError("x")) is ErrorKind.PERMANENT
    assert classify_error(RetryableProviderError("x")) is ErrorKind.TRANSIENT


# --- Invalid structured output: one repair attempt ---------------------------


def test_pydantic_validation_error_is_invalid_output():
    assert classify_error(make_validation_error()) is ErrorKind.INVALID_OUTPUT


def test_output_parser_exception_is_invalid_output():
    assert (
        classify_error(OutputParserException("not json")) is ErrorKind.INVALID_OUTPUT
    )


# --- Provider neutrality -----------------------------------------------------


def test_a_future_providers_retryable_error_is_transient():
    class FutureProviderThrottleError(ModelError):
        is_retryable = True

    assert classify_error(FutureProviderThrottleError("x")) is ErrorKind.TRANSIENT


def test_a_future_providers_non_retryable_error_is_permanent():
    class FutureProviderPolicyError(ModelError):
        is_retryable = False

    assert classify_error(FutureProviderPolicyError("x")) is ErrorKind.PERMANENT


def test_configuration_error_wins_over_every_other_rule():
    class ConfigurationAndRateLimit(ProviderConfigurationError, ModelRateLimitError):
        pass

    assert classify_error(ConfigurationAndRateLimit("x")) is ErrorKind.NOT_CONFIGURED


# --- What a real ChatOpenAI raises, via an in-memory fake HTTP server --------


def make_model(handler):
    return ChatOpenAI(
        model="gpt-4.1-mini",
        api_key="test-placeholder-secret",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def error_handler(status_code, code=None):
    def handler(_request):
        return httpx.Response(
            status_code,
            json={"error": {"message": "failure", "type": "x", "code": code}},
        )

    return handler


def raising_handler(exception):
    def handler(request):
        raise exception(f"simulated {exception.__name__}", request=request)

    return handler


REAL_CLIENT_CASES = [
    pytest.param(error_handler(401, "invalid_api_key"), ErrorKind.PERMANENT, id="401"),
    pytest.param(error_handler(403), ErrorKind.PERMANENT, id="403"),
    pytest.param(error_handler(404, "model_not_found"), ErrorKind.PERMANENT, id="404"),
    pytest.param(error_handler(400), ErrorKind.PERMANENT, id="400"),
    pytest.param(
        error_handler(429, "rate_limit_exceeded"), ErrorKind.TRANSIENT, id="429"
    ),
    pytest.param(
        error_handler(429, "insufficient_quota"), ErrorKind.PERMANENT, id="429-quota"
    ),
    pytest.param(error_handler(500), ErrorKind.TRANSIENT, id="500"),
    pytest.param(error_handler(503), ErrorKind.TRANSIENT, id="503"),
    pytest.param(raising_handler(httpx.ConnectTimeout), ErrorKind.TRANSIENT, id="timeout"),
    pytest.param(raising_handler(httpx.ConnectError), ErrorKind.TRANSIENT, id="connect"),
]


@pytest.mark.parametrize(("handler", "expected"), REAL_CLIENT_CASES)
def test_real_chat_openai_errors_are_classified_correctly(handler, expected):
    model = make_model(handler)

    with pytest.raises(Exception) as caught:
        model.invoke("hello")

    assert classify_error(caught.value) is expected


@pytest.mark.parametrize(("handler", "expected"), REAL_CLIENT_CASES)
def test_structured_output_path_errors_are_classified_correctly(handler, expected):
    """analyze_node calls with_structured_output, so test that path too."""

    model = make_model(handler).with_structured_output(IncidentReport)

    with pytest.raises(Exception) as caught:
        model.invoke("hello")

    assert classify_error(caught.value) is expected
