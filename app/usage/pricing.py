"""Estimated USD for Anthropic-style usage counters."""

from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings, get_settings


@dataclass(frozen=True)
class TokenRates:
    input_usd_per_mtok: float
    output_usd_per_mtok: float
    cache_read_usd_per_mtok: float
    cache_write_usd_per_mtok: float


def model_tier(model: str | None) -> str:
    name = (model or "").lower()
    if "haiku" in name:
        return "haiku"
    return "sonnet"


def rates_for(model: str | None, settings: Settings | None = None) -> TokenRates:
    s = settings or get_settings()
    if model_tier(model) == "haiku":
        return TokenRates(
            s.usage_haiku_input_usd_per_mtok,
            s.usage_haiku_output_usd_per_mtok,
            s.usage_haiku_cache_read_usd_per_mtok,
            s.usage_haiku_cache_write_usd_per_mtok,
        )
    return TokenRates(
        s.usage_sonnet_input_usd_per_mtok,
        s.usage_sonnet_output_usd_per_mtok,
        s.usage_sonnet_cache_read_usd_per_mtok,
        s.usage_sonnet_cache_write_usd_per_mtok,
    )


def estimate_usd(
    *,
    model: str | None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    settings: Settings | None = None,
) -> float:
    r = rates_for(model, settings)
    million = 1_000_000.0
    usd = (
        input_tokens * r.input_usd_per_mtok
        + output_tokens * r.output_usd_per_mtok
        + cache_read_tokens * r.cache_read_usd_per_mtok
        + cache_write_tokens * r.cache_write_usd_per_mtok
    ) / million
    return round(usd, 6)


def rates_payload(settings: Settings | None = None) -> dict[str, dict[str, float]]:
    s = settings or get_settings()
    return {
        "haiku": {
            "inputUsdPerMtok": s.usage_haiku_input_usd_per_mtok,
            "outputUsdPerMtok": s.usage_haiku_output_usd_per_mtok,
            "cacheReadUsdPerMtok": s.usage_haiku_cache_read_usd_per_mtok,
            "cacheWriteUsdPerMtok": s.usage_haiku_cache_write_usd_per_mtok,
        },
        "sonnet": {
            "inputUsdPerMtok": s.usage_sonnet_input_usd_per_mtok,
            "outputUsdPerMtok": s.usage_sonnet_output_usd_per_mtok,
            "cacheReadUsdPerMtok": s.usage_sonnet_cache_read_usd_per_mtok,
            "cacheWriteUsdPerMtok": s.usage_sonnet_cache_write_usd_per_mtok,
        },
    }
