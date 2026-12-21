from collections.abc import Callable

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI

from responder_lambda.config import AIProviderConfig


class ProviderConfigurationError(RuntimeError):
    """Raised when the selected AI provider cannot be configured."""


ModelFactory = Callable[..., BaseChatModel]


def get_chat_model(
    config: AIProviderConfig,
    *,
    model_factory: ModelFactory | None = None,
) -> BaseChatModel:
    """Create the configured chat model without making an API request."""

    if config.provider != "openai":
        raise NotImplementedError(
            f"The AI provider '{config.provider}' is not implemented yet."
        )

    if config.openai_api_key is None and model_factory is None:
        raise ProviderConfigurationError(
            "OPENAI_API_KEY is required to initialize the OpenAI provider."
        )

    factory = model_factory or ChatOpenAI

    constructor_args = {
        "model": config.model,
        "temperature": config.temperature,
        "max_completion_tokens": config.max_output_tokens,
        # Our own loop in ai/resilience.py owns retries. Without this the OpenAI
        # SDK would also retry underneath it and multiply the attempts and delays.
        "max_retries": 0,
        # Backstop only. The SDK has no useful default, so a hung request could run
        # until Lambda stops it. The time budget sets a tighter per-call timeout.
        "timeout": config.attempt_timeout_seconds,
    }

    if config.openai_api_key is not None:
        constructor_args["api_key"] = config.openai_api_key.get_secret_value()

    return factory(**constructor_args)
