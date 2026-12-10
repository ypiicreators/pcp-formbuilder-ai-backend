"""
Provider factory: selects and builds the active LLMProvider from config.

The rest of the app calls `get_provider()` and receives whatever adapter the
`LLM_PROVIDER` env var selects. Switching provider = change env + restart, with
no feature-code change (plan section 4.2).
"""

from __future__ import annotations

from functools import lru_cache

from app.config import get_settings
from app.providers.anthropic import AnthropicProvider
from app.providers.azure_openai import AzureOpenAIProvider
from app.providers.base import LLMError, LLMProvider


def build_provider(*, model_override: str | None = None) -> LLMProvider:
    """Construct the provider named by settings.llm_provider."""
    settings = get_settings()
    provider_name = settings.llm_provider.lower().strip()

    if provider_name == "anthropic":
        return AnthropicProvider(
            api_key=settings.anthropic_api_key,
            model=(model_override or settings.anthropic_model).strip(),
            api_version=settings.anthropic_api_version,
            base_url=settings.anthropic_base_url,
            max_tokens=settings.anthropic_max_tokens,
        )

    if provider_name == "azure_openai":
        return AzureOpenAIProvider(
            endpoint=settings.azure_openai_endpoint,
            deployment=settings.azure_openai_deployment,
            api_key=settings.azure_openai_api_key,
            api_version=settings.azure_openai_api_version,
        )

    # Future adapters (openai, bedrock, ollama, ...) slot in here.
    raise LLMError(
        f"Unknown or unconfigured LLM_PROVIDER: '{settings.llm_provider}'. "
        "Supported: anthropic, azure_openai."
    )


@lru_cache
def get_provider() -> LLMProvider:
    """Return a cached provider instance (built once per process)."""
    return build_provider()


@lru_cache
def get_fast_provider() -> LLMProvider:
    """Return a faster/cheaper provider for simple edits, small generate, and spec extract.

    Default ANTHROPIC_FAST_MODEL is Haiku so those paths stay off Sonnet.
    Empty or same as ANTHROPIC_MODEL reuses `get_provider()`.
    """
    settings = get_settings()
    fast_model = (settings.anthropic_fast_model or "").strip()
    if (
        settings.llm_provider.lower().strip() == "anthropic"
        and fast_model
        and fast_model != settings.anthropic_model.strip()
    ):
        return build_provider(model_override=fast_model)
    return get_provider()


@lru_cache
def get_vision_provider() -> LLMProvider | None:
    """
    Haiku (or ANTHROPIC_VISION_MODEL) for screenshot transcription.

    Independent of LLM_PROVIDER so form generation can stay on Sonnet/Azure
    while screenshots still go to Anthropic vision. None if unset or no key.
    """
    settings = get_settings()
    model = (settings.anthropic_vision_model or "").strip()
    if not model or not settings.anthropic_api_key:
        return None
    return AnthropicProvider(
        api_key=settings.anthropic_api_key,
        model=model,
        api_version=settings.anthropic_api_version,
        base_url=settings.anthropic_base_url,
        max_tokens=settings.doc_screenshot_transcribe_max_tokens,
        timeout_seconds=settings.anthropic_vision_timeout_seconds,
    )
