from datetime import UTC, datetime, timedelta

from holm.news import FinnhubNewsClient, NewsItem, fresh_news


def test_news_filter_keeps_only_last_hour():
    now = datetime.now(UTC)
    items = [
        NewsItem("fresh", "wire", now - timedelta(minutes=20), "https://example.test/a"),
        NewsItem("old", "wire", now - timedelta(minutes=61), "https://example.test/b"),
        NewsItem("future", "wire", now + timedelta(minutes=1), "https://example.test/c"),
    ]
    assert [item.title for item in fresh_news(items, now)] == ["fresh"]


def test_naive_timestamp_is_rejected():
    now = datetime.now(UTC)
    item = NewsItem("unknown time", "wire", datetime.now(), "https://example.test")
    assert fresh_news([item], now) == []


def test_finnhub_payload_normalization():
    now = int(datetime.now(UTC).timestamp())
    rows = [{
        "id": 123, "datetime": now, "headline": "Crypto market update",
        "source": "Wire", "summary": "Short summary", "url": "https://example.test/news",
        "related": "BTC,ETH",
    }]
    item = FinnhubNewsClient.normalize_payload(rows, "crypto")[0]
    assert item.category == "crypto"
    assert item.instruments == ("BTC", "ETH")
    assert item.item_id == "123"
