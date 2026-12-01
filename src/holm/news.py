from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


@dataclass(frozen=True)
class NewsItem:
    title: str
    source: str
    published_at: datetime
    url: str
    instruments: tuple[str, ...] = ()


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
