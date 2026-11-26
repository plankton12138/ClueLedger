"""Published USD reference rates for directly connected token-billed models."""

from __future__ import annotations

from dataclasses import dataclass

from tau_agent.messages import Usage


@dataclass(frozen=True, slots=True)
class TokenPrices:
    """USD per million tokens; cache writes, if present, are not cache hits."""

    uncached_input: float
    cached_input: float
    output: float

    def estimate_usd(self, usage: Usage) -> float | None:
        if not {"input", "output", "cache_read"} <= usage.model_fields_set:
            return None
        uncached, cached = usage.input + usage.cache_write, usage.cache_read
        if min(usage.input, usage.cache_write, cached, usage.output) < 0 or uncached + cached == 0:
            return None
        return (
            uncached * self.uncached_input + cached * self.cached_input + usage.output * self.output
        ) / 1_000_000


# Reference peak rates; not an account's actual time-of-day billing or discounts.
# https://api-docs.deepseek.com/quick_start/pricing (2026-11-22)
_DEEPSEEK_FLASH = TokenPrices(uncached_input=0.3, cached_input=0.006, output=1.2)
_DEEPSEEK_PRICES = {
    "deepseek-flash": _DEEPSEEK_FLASH,
    "deepseek-v4-flash": _DEEPSEEK_FLASH,
    "deepseek-v4-flash-vision-exp": _DEEPSEEK_FLASH,
    "deepseek-v4-pro": TokenPrices(uncached_input=1.32, cached_input=0.044, output=3.96),
}


def official_token_prices(base_url: str, model: str) -> TokenPrices | None:
    """Only match exact model IDs on the official endpoint, never mirrors or relays."""
    if base_url.rstrip("/") in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}:
        return _DEEPSEEK_PRICES.get(model)
    return None
