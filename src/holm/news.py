from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx


@dataclass(frozen=True)
class NewsItem:
    title: str
    source: str
    published_at: datetime
    url: str
    instruments: tuple[str, ...] = ()
    summary: str = ""
    category: str = ""
    item_id: str = ""


def fresh_news(items: list[NewsItem], now: datetime | None = None) -> list[NewsItem]:
    """Return verified items no older than one hour; future-dated items are rejected."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    cutoff = current - timedelta(minutes=60)
    accepted = []
    for item in items:
        published = item.published_at
        if published.tzinfo is None:
            continue
        if cutoff <= published <= current:
            accepted.append(item)
    return sorted(accepted, key=lambda item: item.published_at, reverse=True)


class NewsDataError(RuntimeError):
    pass


class FinnhubNewsClient:
    """Read-only Finnhub market news client; authenticates via X-Finnhub-Token header."""

    def __init__(self, api_key: str, timeout: float = 10.0) -> None:
        if not api_key.strip():
            raise ValueError("Finnhub news API key is required")
        self._api_key = api_key.strip()
        self._timeout = timeout
        self._base_url = "https://finnhub.io/api/v1"

    @staticmethod
    def normalize_payload(payload: list[dict], category: str) -> list[NewsItem]:
        items = []
        for row in payload:
            try:
                published = datetime.fromtimestamp(int(row["datetime"]), UTC)
                items.append(NewsItem(
                    title=str(row["headline"]).strip(),
                    source=str(row.get("source") or "Unknown"),
                    published_at=published,
                    url=str(row.get("url") or ""),
                    instruments=tuple(
                        value.strip().upper() for value in str(row.get("related") or "").split(",")
                        if value.strip()
                    ),
                    summary=str(row.get("summary") or ""),
                    category=category,
                    item_id=str(row.get("id") or ""),
                ))
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        return items

    async def _category(self, category: str) -> list[NewsItem]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(
                    f"{self._base_url}/news",
                    params={"category": category},
                    headers={"X-Finnhub-Token": self._api_key},
                )
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPStatusError as exc:
            raise NewsDataError(
                f"Finnhub returned HTTP {exc.response.status_code}"
            ) from None
        except (httpx.HTTPError, ValueError) as exc:
            raise NewsDataError("Finnhub news request or JSON parsing failed") from exc
        if not isinstance(payload, list):
            raise NewsDataError("Finnhub returned an unexpected news payload")
        return self.normalize_payload(payload, category)

    async def latest(self) -> list[NewsItem]:
        categories = await asyncio.gather(
            self._category("crypto"), self._category("forex")
        )
        deduplicated = {
            item.item_id or item.url or item.title: item
            for group in categories for item in group
        }
        return fresh_news(list(deduplicated.values()))
