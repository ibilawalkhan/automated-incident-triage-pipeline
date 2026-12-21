"""Supply the OpenAI API key from Secrets Manager when it is not in the environment."""

import logging
import time
from collections.abc import Callable
from typing import Any

from pydantic import SecretStr

from responder_lambda.aws_secrets import SecretReadError, read_secret_string
from responder_lambda.config import AIProviderConfig

logger = logging.getLogger(__name__)

# A rotated key is picked up within this time by a warm Lambda container.
CACHE_SECONDS = 300.0

_cache: dict[str, tuple[float, SecretStr]] = {}


def clear_openai_key_cache() -> None:
    _cache.clear()


def with_openai_api_key(
    config: AIProviderConfig,
    *,
    client: Any = None,
    clock: Callable[[], float] = time.monotonic,
) -> AIProviderConfig:
    """Return the config with an API key, if one can be found.

    A key already set through OPENAI_API_KEY wins. Otherwise the secret named by
    OPENAI_SECRET_ID is read; it must hold the key as a plain string. If neither
    works, the config is returned unchanged and the provider reports that it is
    not configured, which produces the evidence-only fallback.

    Only fixed codes are logged, never the secret or the AWS message.
    """

    if config.openai_api_key is not None and config.openai_api_key.get_secret_value():
        return config

    if config.provider != "openai" or not config.openai_secret_id:
        return config

    secret_id = config.openai_secret_id
    cached = _cache.get(secret_id)

    if cached and clock() - cached[0] < CACHE_SECONDS:
        return config.model_copy(update={"openai_api_key": cached[1]})

    try:
        value = read_secret_string(secret_id, client=client).strip()
    except SecretReadError as error:
        logger.warning("OpenAI key could not be loaded: %s", error.code)
        return config

    # A JSON object is not a key. Sending it to OpenAI would leak other fields.
    if not value or value.startswith(("{", "[")):
        logger.warning("OpenAI key could not be loaded: SECRET_NOT_A_PLAIN_KEY")
        return config

    key = SecretStr(value)
    _cache[secret_id] = (clock(), key)

    return config.model_copy(update={"openai_api_key": key})
