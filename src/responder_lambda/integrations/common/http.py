import logging
from urllib.parse import SplitResult, urlsplit

import httpx

from responder_lambda.integrations.common.errors import IntegrationError

# Connect quickly, but allow a slower response. Used when no client is injected.
DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


def quiet_http_logging() -> None:
    """Stop httpx and httpcore from logging request URLs.

    httpx logs every request URL at INFO level, and a Slack webhook URL is
    itself a secret. Lambda sets the root logger to INFO, so without this the
    webhook address would be written to CloudWatch Logs.
    """

    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def create_http_client(timeout: httpx.Timeout = DEFAULT_TIMEOUT) -> httpx.Client:
    """A client that never follows redirects, so credentials cannot be forwarded."""

    quiet_http_logging()

    return httpx.Client(timeout=timeout, follow_redirects=False)


def https_parts(value: object) -> SplitResult | None:
    """Parse a URL, returning None unless it is https with a host and no credentials."""

    if not isinstance(value, str):
        return None

    parts = urlsplit(value)

    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        return None

    return parts


def send_request(
    client: httpx.Client, method: str, url: str, *, prefix: str, **kwargs
) -> httpx.Response:
    """Send a request, turning every transport failure into a fixed code.

    The code is "<PREFIX>_TIMEOUT" or "<PREFIX>_NETWORK_ERROR:<ExceptionType>".
    The original exception is dropped (`from None`) because its text can contain
    the URL, which for Slack is a secret.
    """

    try:
        return client.request(method, url, **kwargs)
    except httpx.TimeoutException:
        raise IntegrationError(f"{prefix}_TIMEOUT") from None
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise IntegrationError(
            f"{prefix}_NETWORK_ERROR:{type(error).__name__}"
        ) from None
