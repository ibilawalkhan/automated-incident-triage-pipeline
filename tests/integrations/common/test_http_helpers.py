import logging

import httpx
import pytest

from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.common.http import (
    create_http_client,
    https_parts,
    quiet_http_logging,
    send_request,
)

URL = "https://hooks.example.com/services/TPLACEHOLDER/secret-path"


def client_for(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# --- https_parts ------------------------------------------------------------------


def test_a_plain_https_url_is_accepted():
    parts = https_parts("https://example.com/path")

    assert parts.hostname == "example.com"
    assert parts.netloc == "example.com"


@pytest.mark.parametrize(
    "value",
    [
        "http://example.com",
        "https://user:pass@example.com",
        "https://user@example.com",
        "https:///path",
        "example.com",
        "",
        None,
        5,
        ["https://example.com"],
    ],
)
def test_unsafe_or_malformed_urls_are_rejected(value):
    assert https_parts(value) is None


# --- send_request -----------------------------------------------------------------


def test_a_successful_request_returns_the_response_and_passes_options_through():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text="fine")

    response = send_request(
        client_for(handler),
        "POST",
        URL,
        prefix="X",
        json={"a": 1},
        headers={"Accept": "application/json"},
    )

    assert response.text == "fine"
    assert seen[0].method == "POST"
    assert seen[0].headers["accept"] == "application/json"


def test_http_error_statuses_are_returned_not_raised():
    response = send_request(
        client_for(lambda r: httpx.Response(500)), "GET", URL, prefix="X"
    )

    assert response.status_code == 500


def test_timeouts_use_the_prefix_and_hide_the_original_error():
    def handler(request):
        raise httpx.ReadTimeout("slow " + URL)

    with pytest.raises(IntegrationError) as error:
        send_request(client_for(handler), "GET", URL, prefix="ABC")

    assert error.value.code == "ABC_TIMEOUT"
    assert error.value.__suppress_context__ is True
    assert "hooks.example.com" not in str(error.value)


def test_network_errors_use_the_prefix_and_exception_type_only():
    def handler(request):
        raise httpx.ConnectError("could not reach " + URL)

    with pytest.raises(IntegrationError) as error:
        send_request(client_for(handler), "GET", URL, prefix="ABC")

    assert error.value.code == "ABC_NETWORK_ERROR:ConnectError"
    assert error.value.__suppress_context__ is True
    assert "hooks.example.com" not in str(error.value)


def test_an_invalid_url_is_reported_as_a_network_error():
    with pytest.raises(IntegrationError) as error:
        send_request(
            client_for(lambda r: httpx.Response(200)),
            "GET",
            "https://example.com:abc/x",
            prefix="ABC",
        )

    assert error.value.code.startswith("ABC_NETWORK_ERROR:")


# --- client factory and logging ---------------------------------------------------


def test_the_default_client_never_follows_redirects():
    client = create_http_client()

    assert client.follow_redirects is False
    client.close()


def test_the_default_client_has_timeouts():
    client = create_http_client()

    assert client.timeout.connect == 5.0
    assert client.timeout.read == 10.0
    client.close()


def test_quieting_raises_the_httpx_loggers_above_info():
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.NOTSET)

    quiet_http_logging()

    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
