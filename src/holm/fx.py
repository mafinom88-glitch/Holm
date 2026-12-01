from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


FX_CURRENCIES = frozenset({
    "USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "CNY", "CNH",
    "HKD", "SGD", "NOK", "SEK", "DKK", "PLN", "CZK", "HUF", "TRY", "ZAR",
    "MXN", "BRL", "INR", "KRW", "THB", "AED", "SAR", "ILS", "TWD", "XAU",
})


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


def normalize_fx_symbol(symbol: str) -> str:
    value = symbol.upper().replace("/", "").replace("_", "")
    if value == "XAUUSD":
        return value
    if len(value) != 6 or not value.isalpha():
        raise ValueError("Expected a six-letter FX pair or XAU/USD")
    if value[:3] not in FX_CURRENCIES or value[3:] not in FX_CURRENCIES:
        raise ValueError("Unsupported FX currency code")
    return value


def is_fx_symbol(symbol: str) -> bool:
    try:
        normalize_fx_symbol(symbol)
        return True
    except ValueError:
        return False
