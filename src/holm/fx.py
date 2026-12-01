from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid: float
    ask: float
    timestamp: datetime

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2


class ReadOnlyFXProvider(Protocol):
    async def quote(self, symbol: str) -> Quote: ...


class FXProviderNotConfigured(RuntimeError):
    pass


def normalize_fx_symbol(symbol: str) -> str:
    value = symbol.upper().replace("/", "").replace("_", "")
    if value == "XAUUSD":
        return value
    if len(value) != 6 or not value.isalpha():
        raise ValueError("Expected a six-letter FX pair or XAU/USD")
    return value


def get_fx_provider(name: str) -> ReadOnlyFXProvider:
    raise FXProviderNotConfigured(
        f"No FX/XAU provider adapter configured (requested provider: {name or 'none'})"
    )
