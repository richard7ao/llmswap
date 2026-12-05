"""The providers llmswap knows. Adding one is one module plus one line here."""

from __future__ import annotations

from llmswap.providers.base import Provider, ProviderError


def _factories() -> dict[str, type[Provider]]:
    from llmswap.providers.claude import ClaudeProvider
    from llmswap.providers.codex import CodexProvider
    from llmswap.providers.gemini import GeminiProvider

    return {p.id: p for p in (ClaudeProvider, CodexProvider, GeminiProvider)}


def provider_ids() -> list[str]:
    return list(_factories())


def get(provider_id: str) -> Provider:
    try:
        return _factories()[provider_id]()
    except KeyError:
        raise ProviderError(
            f"unknown provider {provider_id!r}; choose one of: {', '.join(provider_ids())}"
        ) from None


def all_providers() -> list[Provider]:
    return [cls() for cls in _factories().values()]
