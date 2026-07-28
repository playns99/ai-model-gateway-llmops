"""Provider registry.

Add a new upstream by writing one adapter class and registering it here —
nothing else in the gateway needs to change.
"""

from __future__ import annotations

from .anthropic import AnthropicProvider
from .base import Provider, ProviderError
from .mock import MockProvider
from .ollama import OllamaProvider
from .openai import AzureOpenAIProvider, OpenAIProvider

__all__ = [
    "Provider", "ProviderError", "MockProvider", "OpenAIProvider",
    "AzureOpenAIProvider", "AnthropicProvider", "OllamaProvider",
    "build_registry",
]


def build_registry() -> dict[str, Provider]:
    """Instantiate every known provider (credentials come from the environment)."""
    return {
        "mock": MockProvider(),
        "openai": OpenAIProvider(),
        "azure": AzureOpenAIProvider(),
        "anthropic": AnthropicProvider(),
        "ollama": OllamaProvider(),
    }
