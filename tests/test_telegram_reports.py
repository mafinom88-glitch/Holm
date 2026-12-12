import asyncio
from types import SimpleNamespace

import pytest

import holm.telegram_bot as telegram_bot
from holm.engine_runtime import EngineRegistry
from holm.telegram_bot import _render


def test_report_is_arabic_and_includes_historical_win_rate_disclaimer():
    result = SimpleNamespace(
        symbol="BTCUSDT Futures",
        direction="BUY",
        score=82,
        quality="HIGH",
        status="NO_SIGNAL",
        evidence=["Short-term mean alignment supports BUY"],
        cautions=["Probabilistic analysis, not a guarantee or execution instruction"],
        plan=None,
    )
    report = _render(result)
    assert "الاتجاه: شراء" in report
    assert "الأدلة الفنية" in report
    assert "نسبة النجاح التاريخية: غير متاحة" in report
    assert "لا ينفذ صفقات" in report


@pytest.mark.asyncio
async def test_proactive_alerts_send_once_per_setup_change(monkeypatch):
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)
    sent = []

    async def fake_send_result(bot, chat_id, result, news, record_timeframes=None):
        sent.append((chat_id, result.symbol))

    monkeypatch.setattr(telegram_bot, "_send_result", fake_send_result)
    monkeypatch.setattr(telegram_bot, "_news_for_result", lambda app, result: [])
    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}),
            "active_alerts": {},
        },
    )
    plan = {
        "entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0,
        "take_profit": 104.0, "risk_reward": 2.0,
    }
    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
              "low": 100.0, "close": 100.8, "volume": 100}
    frame = SimpleNamespace(
        status="ALERT_CANDIDATE", plan=plan, direction="BUY", score=85,
        quality="HIGH", chart_data=[candle, candle], live_price=100.5,
    )
    result = SimpleNamespace(
        symbol="AAAUSDT Futures",
        timeframe_analyses={"15m": frame},
    )

    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert app.bot_data["pending_symbols"] == set()
    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert len(sent) == 1

    frame.plan = {**plan, "take_profit": 105.0}
    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert len(sent) == 2


def test_invalidation_translation_removes_english_suffix():
    translated = telegram_bot._translate_line(
        "15m close above 0.06056 invalidates this setup"
    )
    assert translated == "إغلاق فريم 15 دقيقة أعلى 0.06056 يبطل السيناريو"
    assert "invalidates this setup" not in translated


def test_selected_plan_fvg_translation_identifies_entry_zone():
    translated = telegram_bot._translate_line(
        "Selected bearish FVG 0.06041-0.06056; used as the entry zone"
    )
    assert "0.06041" in translated and "0.06056" in translated
    assert "نفسها منطقة الدخول" in translated



def test_market_identity_labels_only_binance_usdm_futures():
    futures = SimpleNamespace(symbol="AIAUSDT Futures")
    assert telegram_bot._market_identity(futures) == (
        "AIA (AIA)", "AIAUSDT", "Binance USD-M Futures"
    )


def test_entry_readiness_requires_closed_confirmation_and_price_in_zone():
    now_ms = 1_800_000_000_000
    plan = {
        "entry_low": 100.0, "entry_high": 101.0,
        "stop_loss": 99.0, "take_profit": 104.0,
    }
    confirmed = {
        "timestamp": now_ms - 900_000,
        "open": 100.2, "high": 101.0, "low": 100.0,
        "close": 100.8, "volume": 10,
    }
    item = SimpleNamespace(
        plan=plan, direction="BUY",
        chart_data=[dict(confirmed), dict(confirmed)],
        live_price=100.5,
    )

    ready = telegram_bot._entry_readiness(item, "15m", now_ms)
    assert ready.startswith("جاهزة الآن")

    outside = {**confirmed, "close": 102.0, "high": 102.0}
    item.chart_data = [dict(confirmed), outside]
    item.live_price = 102.0
    waiting = telegram_bot._entry_readiness(item, "15m", now_ms)
    assert "خرج من منطقة الدخول" in waiting


def test_each_timeframe_report_shows_entry_decision_prices_and_market_type():
    frame = SimpleNamespace(
        direction="BUY", score=80, quality="HIGH", status="ALERT_CANDIDATE",
        plan={
            "entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0,
            "take_profit": 104.0, "risk_reward": 2.0,
            "entry_condition": (
                "Wait for a retest of the bullish FVG and a bullish close from the zone"
            ),
            "invalidation": "15m close below 100 invalidates this setup",
        },
        chart_data=[],
        evidence=[], cautions=[],
    )
    result = SimpleNamespace(
        symbol="BTCUSDT Futures",
        timeframe_analyses={key: frame for key in ("15m", "1h", "4h", "1d")},
    )

    report = _render(result)
    assert "اسم الأصل: Bitcoin (BTC)" in report
    assert "السوق: Binance USD-M Futures" in report
    assert report.count("حالة الدخول:") == 4
    assert report.count("سعر الدخول: غير جاهز — منطقة الانتظار 100 – 101") == 4
    assert report.count("وقف الخسارة: 99") == 4
    assert report.count("الهدف: 104") == 4
    assert report.count("نسبة النجاح التاريخية العامة لفريم") == 4
    assert "قوة التحليل ليست احتمال ربح" in report



def test_copy_keyboard_provides_asset_entry_stop_and_target_for_each_timeframe():
    from telegram import CopyTextButton

    frame = SimpleNamespace(
        plan={
            "entry_low": 100.0, "entry_high": 101.5,
            "stop_loss": 99.0, "take_profit": 104.0,
        }
    )
    result = SimpleNamespace(
        symbol="BTCUSDT Futures",
        timeframe_analyses={key: frame for key in ("15m", "1h", "4h", "1d")},
    )

    keyboard = telegram_bot._copy_keyboard(result)

    assert keyboard is not None
    assert len(keyboard.inline_keyboard) == 4
    assert all(len(row) == 4 for row in keyboard.inline_keyboard)
    copied = [
        button.copy_text.text
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert copied.count("Bitcoin (BTC) (BTCUSDT)") == 4
    assert copied.count("BTCUSDT | 15د | لا يوجد دخول مؤكد") == 1
    assert copied.count("BTCUSDT | 15د | SL غير متاح") == 1
    assert copied.count("BTCUSDT | 15د | TP غير متاح") == 1
    assert all(isinstance(button.copy_text, CopyTextButton)
               for row in keyboard.inline_keyboard for button in row)


@pytest.mark.asyncio
async def test_send_result_places_each_timeframes_copy_buttons_under_its_own_section(monkeypatch):
    sent = []

    class FakeBot:
        async def send_message(self, **kwargs):
            sent.append(kwargs)

    frame = SimpleNamespace(plan=None)
    result = SimpleNamespace(
        symbol="BTCUSDT Futures",
        timeframe_analyses={key: frame for key in ("15m", "1h")},
    )
    monkeypatch.setattr(
        telegram_bot,
        "_render",
        lambda result, news: (
            "تحليل Holm متعدد الأطر — BTCUSDT\\n"
            "━━ 15 دقيقة ━━\\nتقرير 15 دقيقة\\n"
            "━━ ساعة ━━\\nتقرير الساعة\\n"
            "الأخبار خلال آخر 60 دقيقة: لا توجد\\n"
            "Holm للقراءة والتحليل فقط"
        ),
    )
    monkeypatch.setattr(telegram_bot, "render_chart", lambda result: None)

    await telegram_bot._send_result(FakeBot(), 123, result)

    messages_with_keyboard = [message for message in sent if message.get("reply_markup")]
    assert len(messages_with_keyboard) == 2
    assert "15 دقيقة" in messages_with_keyboard[0]["text"]
    assert "تقرير 15 دقيقة" in messages_with_keyboard[0]["text"]
    assert "ساعة" not in messages_with_keyboard[0]["text"]
    assert len(messages_with_keyboard[0]["reply_markup"].inline_keyboard) == 1
    assert len(messages_with_keyboard[1]["reply_markup"].inline_keyboard) == 1
    assert "تقرير الساعة" in messages_with_keyboard[1]["text"]
    assert "15 دقيقة" not in messages_with_keyboard[1]["text"]
    assert sent[-1]["text"].startswith("الأخبار خلال آخر 60 دقيقة:")
    assert "Holm للقراءة والتحليل فقط" in sent[-1]["text"]


def test_copy_keyboard_can_be_limited_to_one_timeframe():
    frame = SimpleNamespace(
        plan={
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 99.0, "take_profit": 104.0,
        }
    )
    result = SimpleNamespace(
        symbol="BTCUSDT Futures",
        timeframe_analyses={key: frame for key in ("15m", "1h", "4h", "1d")},
    )

    keyboard = telegram_bot._copy_keyboard(result, ("1h",))

    assert keyboard is not None
    assert len(keyboard.inline_keyboard) == 1
    assert all(button.text.startswith("1س") for button in keyboard.inline_keyboard[0])


@pytest.mark.asyncio
async def test_failed_proactive_delivery_does_not_mark_setup_as_sent(monkeypatch):
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)

    async def fail_send(*args, **kwargs):
        raise RuntimeError("temporary Telegram failure")

    monkeypatch.setattr(telegram_bot, "_send_result", fail_send)
    monkeypatch.setattr(telegram_bot, "_news_for_result", lambda app, result: [])
    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}),
            "active_alerts": {},
        },
    )
    plan = {
        "entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0,
        "take_profit": 104.0, "risk_reward": 2.0,
    }
    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
              "low": 100.0, "close": 100.8, "volume": 100}
    frame = SimpleNamespace(
        status="ALERT_CANDIDATE", plan=plan, direction="BUY", score=85,
        quality="HIGH", chart_data=[candle, candle], live_price=100.5,
    )
    result = SimpleNamespace(
        symbol="AAAUSDT Futures", timeframe_analyses={"15m": frame}
    )

    with pytest.raises(RuntimeError):
        await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")

    assert app.bot_data["active_alerts"] == {}


@pytest.mark.asyncio
async def test_proactive_delivery_records_only_changed_timeframes(monkeypatch):
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)
    sent = []

    async def fake_send_result(bot, chat_id, result, news, record_timeframes=None):
        sent.append(record_timeframes)

    monkeypatch.setattr(telegram_bot, "_send_result", fake_send_result)
    monkeypatch.setattr(telegram_bot, "_news_for_result", lambda app, result: [])
    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}),
            "active_alerts": {"AAAUSDT Futures:1h": "BUY|90.0|101.0|99.0|104.0|READY"},
        },
    )
    plan = {
        "entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0,
        "take_profit": 104.0, "risk_reward": 2.0,
    }
    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
              "low": 100.0, "close": 100.8, "volume": 10}
    changed = SimpleNamespace(
        status="ALERT_CANDIDATE", plan=plan, direction="BUY", score=85,
        quality="HIGH", chart_data=[candle, candle], live_price=100.5,
    )
    unchanged = SimpleNamespace(
        status="ALERT_CANDIDATE",
        plan={**plan, "entry_low": 90.0},
        direction="BUY", score=85, quality="HIGH",
        chart_data=[candle, candle], live_price=100.5,
    )
    monkeypatch.setattr(telegram_bot, "_entry_readiness_score", lambda *args: 100)
    result = SimpleNamespace(
        symbol="AAAUSDT Futures",
        timeframe_analyses={"15m": changed, "1h": unchanged},
    )

    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")

    assert sent == [{"15m"}]
    assert app.bot_data["active_alerts"]["AAAUSDT Futures:15m"].startswith("BUY|")


def test_entry_readiness_never_uses_last_candle_as_live_price():
    now_ms = 1_800_000_000_000
    plan = {"entry_low": 100.0, "entry_high": 101.0}
    closed = {
        "timestamp": now_ms - 900_000,
        "open": 100.2, "high": 101.0, "low": 100.0,
        "close": 100.8, "volume": 10,
    }
    item = SimpleNamespace(
        plan=plan, direction="BUY",
        chart_data=[dict(closed), dict(closed)],
        live_price=None,
    )

    result = telegram_bot._entry_readiness(item, "15m", now_ms)

    assert "لم تتوفر قراءة سعر لحظية" in result
    assert "جاهزة الآن" not in result


def test_news_attached_to_report_is_rechecked_for_one_hour_freshness():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from holm.news import NewsItem
    from holm.telegram_bot import _news_for_result

    now = datetime.now(UTC)
    app = SimpleNamespace(bot_data={"news_items": [
        NewsItem(
            "fresh", "wire", now - timedelta(minutes=20),
            "https://example.test/fresh", category="crypto",
        ),
        NewsItem(
            "stale", "wire", now - timedelta(minutes=70),
            "https://example.test/stale", category="crypto",
        ),
        NewsItem(
            "wrong market", "wire", now - timedelta(minutes=5),
            "https://example.test/fx", category="equities",
        ),
    ]})
    result = SimpleNamespace(symbol="BTCUSDT Futures")

    assert [item.title for item in _news_for_result(app, result)] == ["fresh"]



@pytest.mark.asyncio
async def test_proactive_send_includes_only_changed_timeframe_sections(monkeypatch):
    monkeypatch.setattr(telegram_bot, "get_state", lambda key, default=None: default)
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)
    sent = []
    recorded = []

    class FakeBot:
        async def send_message(self, **kwargs):
            sent.append(kwargs)

    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
              "low": 100.0, "close": 100.8, "volume": 10}
    frame = SimpleNamespace(
        direction="BUY", chart_data=[candle, candle], live_price=100.5,
        plan={
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 99.0, "take_profit": 104.0,
        },
    )
    result = SimpleNamespace(
        symbol="BTCUSDT Futures",
        timeframe_analyses={"15m": frame, "1h": frame},
    )
    monkeypatch.setattr(
        telegram_bot,
        "_render",
        lambda result, news: (
            "تحليل Holm متعدد الأطر — BTCUSDT\\n"
            "━━ 15 دقيقة ━━\\nOLD_15M_SECTION\\n"
            "━━ ساعة ━━\\nCHANGED_1H_SECTION\\n"
            "الأخبار خلال آخر 60 دقيقة: لا توجد\\n"
            "Holm للقراءة والتحليل فقط"
        ),
    )
    monkeypatch.setattr(telegram_bot, "render_chart", lambda result: None)
    monkeypatch.setattr(telegram_bot, "_entry_readiness_score", lambda *args: 100)
    monkeypatch.setattr(
        telegram_bot, "record_report",
        lambda **kwargs: recorded.append(kwargs["timeframe"]),
    )

    await telegram_bot._send_result(
        FakeBot(), 123, result, record_timeframes={"1h"}
    )

    message_text = "\\n".join(item["text"] for item in sent)
    keyboard_messages = [item for item in sent if item.get("reply_markup")]
    assert "CHANGED_1H_SECTION" in message_text
    assert "OLD_15M_SECTION" not in message_text
    assert len(keyboard_messages) == 1
    assert len(keyboard_messages[0]["reply_markup"].inline_keyboard) == 1
    assert recorded == ["1h"]


@pytest.mark.asyncio
async def test_manual_analysis_rejects_symbols_outside_active_usdm_perpetual_universe(monkeypatch):
    replies = []
    analyzed = []

    class Message:
        async def reply_text(self, text):
            replies.append(text)

    class Client:
        async def tradable_universe(self):
            return [("futures", "BTCUSDT")]

    async def fake_analyze(client, symbol, min_score, settings):
        analyzed.append(symbol)
        return SimpleNamespace(symbol=f"{symbol} Futures")

    async def fake_send_result(bot, chat_id, result, news):
        return None

    monkeypatch.setattr(telegram_bot, "analyze_crypto", fake_analyze)
    monkeypatch.setattr(telegram_bot, "_send_result", fake_send_result)
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=123),
        effective_message=Message(),
    )
    context = SimpleNamespace(
        args=["BTCUSDT", "futures"],
        application=SimpleNamespace(bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}, min_signal_score=75),
            "market_client": Client(),
        }),
        bot=object(),
    )

    await telegram_bot.analyze(update, context)

    assert analyzed == ["BTCUSDT"]
    assert replies == []


@pytest.mark.asyncio
async def test_manual_analysis_does_not_analyze_non_perpetual_or_unlisted_symbols(monkeypatch):
    replies = []
    analyzed = []

    class Message:
        async def reply_text(self, text):
            replies.append(text)

    class Client:
        async def tradable_universe(self):
            return [("futures", "BTCUSDT")]

    async def fake_analyze(*args, **kwargs):
        analyzed.append(args[1])
        raise AssertionError("unsupported symbol must not reach analysis")

    monkeypatch.setattr(telegram_bot, "analyze_crypto", fake_analyze)
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=123),
        effective_message=Message(),
    )
    context = SimpleNamespace(
        args=["ETHUSDT"],
        application=SimpleNamespace(bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}, min_signal_score=75),
            "market_client": Client(),
        }),
        bot=object(),
    )

    await telegram_bot.analyze(update, context)

    assert analyzed == []
    assert len(replies) == 1
    assert "غير مدرج حالياً" in replies[0]


def test_legacy_spot_state_is_filtered_during_futures_migration():
    markets = [
        ["futures", "BTCUSDT"],
        ["spot", "BTCUSDT"],
        ["spot", "ETHUSDT"],
        ["futures", "ETHUSDT"],
        ["forex", "EURUSD"],
        ["futures", "BTCUSDT"],
    ]
    alerts = {
        "BTCUSDT Futures:1h": "BUY|1",
        "ETHUSDT Spot:15m": "SELL|2",
        "EURUSD Forex:1d": "BUY|3",
    }

    clean_markets, clean_alerts = telegram_bot._futures_only_persisted_state(
        markets, alerts,
    )

    assert clean_markets == {
        ("futures", "BTCUSDT"),
        ("futures", "ETHUSDT"),
    }
    assert clean_alerts == {"BTCUSDT Futures:1h": "BUY|1"}



def test_legacy_forex_state_keys_are_deleted_without_touching_other_state(tmp_path):
    from holm.performance import delete_state, get_state, set_state

    db_path = str(tmp_path / "holm.sqlite3")
    set_state("fx_scan_cursor", 45, db_path=db_path)
    set_state("known_fx_symbols", ["OLDPAIR", "OLDPAIR2"], db_path=db_path)
    set_state("active_fx_alerts", {"OLDPAIR Legacy:1h": "BUY"}, db_path=db_path)
    set_state("crypto_scan_cursor", 123, db_path=db_path)
    set_state("active_alerts", {"BTCUSDT Futures:1h": "BUY"}, db_path=db_path)

    for key in ("fx_scan_cursor", "known_fx_symbols", "active_fx_alerts"):
        delete_state(key, db_path=db_path)
        assert get_state(key, db_path=db_path) is None

    assert get_state("crypto_scan_cursor", db_path=db_path) == 123
    assert get_state("active_alerts", db_path=db_path) == {
        "BTCUSDT Futures:1h": "BUY"
    }

@pytest.mark.asyncio
async def test_progressive_readiness_updates_at_90_and_100_without_scan_spam(monkeypatch):
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)
    sent = []
    readiness = {"value": 80}

    async def fake_send_result(bot, chat_id, result, news, record_timeframes=None):
        sent.append(set(record_timeframes or ()))

    monkeypatch.setattr(telegram_bot, "_send_result", fake_send_result)
    monkeypatch.setattr(telegram_bot, "_news_for_result", lambda app, result: [])
    monkeypatch.setattr(
        telegram_bot, "_entry_readiness_score",
        lambda frame, timeframe: readiness["value"],
    )
    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}),
            "active_alerts": {},
        },
    )
    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
              "low": 100.0, "close": 100.8, "volume": 100}
    frame = SimpleNamespace(
        status="ALERT_CANDIDATE",
        plan={
            "entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0,
            "take_profit": 104.0, "risk_reward": 2.0,
        },
        direction="BUY", score=90, quality="HIGH",
        chart_data=[candle, candle], live_price=100.5,
    )
    inactive_frames = {
        timeframe: SimpleNamespace(
            status="NO_SIGNAL", plan=None, direction="NEUTRAL",
            score=0, quality="LOW",
        )
        for timeframe in ("1h", "4h", "1d")
    }
    result = SimpleNamespace(
        symbol="AAAUSDT Futures",
        timeframe_analyses={"15m": frame, **inactive_frames},
    )

    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert "AAAUSDT Futures:15m" not in app.bot_data["active_alerts"]
    assert app.bot_data["pending_symbols"] == set()

    readiness["value"] = 90
    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert sent == []

    readiness["value"] = 95
    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert sent == []

    readiness["value"] = 100
    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert app.bot_data["active_alerts"]["AAAUSDT Futures:15m"].endswith("|READY")
    assert app.bot_data["pending_symbols"] == set()
    assert len(sent) == 1



@pytest.mark.asyncio
async def test_proactive_timeframe_sections_are_sent_by_readiness_priority(monkeypatch):
    monkeypatch.setattr(telegram_bot, "get_state", lambda key, default=None: default)
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)
    sent = []

    class FakeBot:
        async def send_message(self, **kwargs):
            sent.append(kwargs)

    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
              "low": 100.0, "close": 100.8, "volume": 10}
    def make_frame():
        return SimpleNamespace(
            direction="BUY", chart_data=[candle, candle], live_price=100.5,
            plan={
                "entry_low": 100.0, "entry_high": 101.0,
                "stop_loss": 99.0, "take_profit": 104.0,
            },
        )

    frames = {
        "15m": make_frame(),
        "1h": make_frame(),
        "4h": make_frame(),
        "1d": make_frame(),
    }
    readiness = {"15m": 90, "1h": 100, "4h": 95, "1d": 80}
    result = SimpleNamespace(
        symbol="BTCUSDT Futures",
        timeframe_analyses=frames,
    )
    monkeypatch.setattr(
        telegram_bot,
        "_render",
        lambda result, news: (
            "Holm — BTCUSDT\\n"
            "━━ 15 دقيقة ━━\\nSECTION_15M\\n"
            "━━ ساعة ━━\\nSECTION_1H\\n"
            "━━ 4 ساعات ━━\\nSECTION_4H\\n"
            "━━ يومي ━━\\nSECTION_1D\\n"
            "الأخبار خلال آخر 60 دقيقة: لا توجد\\n"
            "Holm للقراءة والتحليل فقط"
        ),
    )
    monkeypatch.setattr(
        telegram_bot,
        "_entry_readiness_score",
        lambda frame, timeframe: readiness[timeframe],
    )
    monkeypatch.setattr(telegram_bot, "render_chart", lambda result: None)
    monkeypatch.setattr(telegram_bot, "record_report", lambda **kwargs: None)

    await telegram_bot._send_result(
        FakeBot(), 123, result,
        record_timeframes={"15m", "1h", "4h", "1d"},
    )

    sections = [
        message["text"]
        for message in sent
        if message.get("reply_markup") is not None
    ]
    section_labels = ("SECTION_1H", "SECTION_4H", "SECTION_15M", "SECTION_1D")
    delivered_order = [
        next(label for label in section_labels if label in message)
        for message in sections
    ]
    assert delivered_order == ["SECTION_1H"]


@pytest.mark.asyncio
async def test_proactive_symbols_are_sent_by_highest_entry_readiness_first(monkeypatch):
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)
    sent_symbols = []

    async def fake_send_result(bot, chat_id, result, news, record_timeframes=None):
        sent_symbols.append(result.symbol)

    monkeypatch.setattr(telegram_bot, "_send_result", fake_send_result)
    monkeypatch.setattr(telegram_bot, "_news_for_result", lambda app, result: [])
    monkeypatch.setattr(
        telegram_bot, "_entry_readiness_score",
        lambda frame, timeframe: frame.readiness,
    )

    def make_result(symbol, readiness, analysis_score):
        now_ms = int(telegram_bot.time.time() * 1000)
        candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
                  "low": 100.0, "close": 100.8, "volume": 10}
        frame = SimpleNamespace(
            status="ALERT_CANDIDATE",
            plan={
                "entry_low": 100.0, "entry_high": 101.0,
                "stop_loss": 99.0, "take_profit": 104.0,
                "risk_reward": 2.0,
            },
            direction="BUY", score=analysis_score, quality="HIGH",
            readiness=readiness, chart_data=[candle, candle], live_price=100.5,
        )
        return SimpleNamespace(
            symbol=f"{symbol} Futures",
            timeframe_analyses={"15m": frame},
        )

    lower = make_result("LOWUSDT", 90, 99)
    highest = make_result("HIGHUSDT", 100, 82)
    middle = make_result("MIDUSDT", 95, 90)
    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}),
            "active_alerts": {},
        },
    )

    # Deliberately provide the least-ready symbol first. Readiness must win
    # over input order and analysis score when prioritizing notifications.
    await telegram_bot._send_changed_opportunities(
        app, [lower, highest, middle], "active_alerts"
    )

    assert sent_symbols == ["HIGHUSDT Futures"]


@pytest.mark.asyncio
async def test_priority_uses_only_changed_timeframes_not_old_ready_setups(monkeypatch):
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)
    sent_symbols = []

    async def fake_send_result(bot, chat_id, result, news, record_timeframes=None):
        sent_symbols.append(result.symbol)

    monkeypatch.setattr(telegram_bot, "_send_result", fake_send_result)
    monkeypatch.setattr(telegram_bot, "_news_for_result", lambda app, result: [])
    monkeypatch.setattr(
        telegram_bot, "_entry_readiness_score",
        lambda frame, timeframe: frame.readiness,
    )

    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
              "low": 100.0, "close": 100.8, "volume": 10}
    def make_frame(readiness, plan):
        return SimpleNamespace(
            status="ALERT_CANDIDATE", plan=plan, direction="BUY",
            score=90, quality="HIGH", readiness=readiness,
            chart_data=[candle, candle], live_price=100.5,
        )

    stable_plan = {
        "entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0,
        "take_profit": 104.0, "risk_reward": 2.0,
    }
    changed_plan = {
        "entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0,
        "take_profit": 105.0, "risk_reward": 2.0,
    }
    low_symbol = SimpleNamespace(
        symbol="AAAUSDT Futures",
        timeframe_analyses={
            "15m": make_frame(100, changed_plan),
            "1h": make_frame(100, stable_plan),
        },
    )
    high_frame = make_frame(100, stable_plan)
    high_frame.score = 95
    high_symbol = SimpleNamespace(
        symbol="BBBUSDT Futures",
        timeframe_analyses={"15m": high_frame},
    )
    stable_fingerprint = "BUY|100.0|101.0|99.0|104.0|READY"
    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}),
            "active_alerts": {
                "AAAUSDT Futures:1h": stable_fingerprint,
            },
        },
    )

    await telegram_bot._send_changed_opportunities(
        app, [low_symbol, high_symbol], "active_alerts"
    )

    # AAA's 1h setup is unchanged; the higher-scoring new BBB setup is sent first.
    assert sent_symbols == ["BBBUSDT Futures", "AAAUSDT Futures"]


@pytest.mark.asyncio
async def test_failed_recipient_retries_without_resending_to_successful_chat(monkeypatch):
    persisted = {}
    sent = []
    fail_chat = {"id": 456}

    def fake_set_state(key, value):
        import copy
        persisted[key] = copy.deepcopy(value)

    async def fake_send_result(bot, chat_id, result, news, record_timeframes=None):
        sent.append(chat_id)
        if chat_id == fail_chat["id"]:
            raise RuntimeError("temporary Telegram failure")

    monkeypatch.setattr(telegram_bot, "set_state", fake_set_state)
    monkeypatch.setattr(telegram_bot, "_send_result", fake_send_result)
    monkeypatch.setattr(telegram_bot, "_news_for_result", lambda app, result: [])
    monkeypatch.setattr(telegram_bot, "_entry_readiness_score", lambda frame, timeframe: 100)

    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids=[123, 456]),
            "active_alerts": {},
        },
    )
    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
              "low": 100.0, "close": 100.8, "volume": 100}
    frame = SimpleNamespace(
        status="ALERT_CANDIDATE",
        plan={
            "entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0,
            "take_profit": 104.0, "risk_reward": 2.0,
        },
        direction="BUY", score=90, quality="HIGH",
        chart_data=[candle, candle], live_price=100.5,
    )
    result = SimpleNamespace(
        symbol="AAAUSDT Futures", timeframe_analyses={"15m": frame}
    )

    with pytest.raises(RuntimeError, match="temporary Telegram failure"):
        await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")

    key = "AAAUSDT Futures:15m"
    assert key in app.bot_data["active_alerts_by_chat"]["123"]
    assert key not in app.bot_data["active_alerts_by_chat"]["456"]
    assert "active_alerts_by_chat" in persisted

    # The first recipient is skipped on retry; only the failed recipient is retried.
    fail_chat["id"] = None
    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert sent == [123, 456, 456]
    assert key in app.bot_data["active_alerts_by_chat"]["456"]
    assert app.bot_data["active_alerts"][key].endswith("|READY")


@pytest.mark.asyncio
async def test_proactive_report_retry_resumes_after_last_acknowledged_part(monkeypatch):
    persisted = {}
    monkeypatch.setattr(
        telegram_bot, "get_state",
        lambda key, default=None: persisted.get(key, default),
    )
    monkeypatch.setattr(
        telegram_bot, "set_state",
        lambda key, value: persisted.__setitem__(key, dict(value)),
    )
    monkeypatch.setattr(telegram_bot, "render_chart", lambda result: None)

    report = "X" * 8000
    monkeypatch.setattr(telegram_bot, "_render", lambda result, news: report)

    class FakeBot:
        def __init__(self):
            self.calls = []
            self.fail_once = True

        async def send_message(self, **kwargs):
            self.calls.append(kwargs["text"])
            if len(self.calls) == 2 and self.fail_once:
                self.fail_once = False
                raise RuntimeError("temporary Telegram failure")

    bot = FakeBot()
    result = SimpleNamespace(symbol="BTCUSDT Futures", timeframe_analyses={})

    with pytest.raises(RuntimeError, match="temporary Telegram failure"):
        await telegram_bot._send_result(
            bot, 123, result, record_timeframes={"15m"}
        )

    assert len(bot.calls) == 2
    assert persisted["alert_delivery_progress"]

    await telegram_bot._send_result(
        bot, 123, result, record_timeframes={"15m"}
    )

    # First chunk was acknowledged before the failure, so retry sends only
    # the remaining chunks. The failed chunk itself is retried.
    assert len(bot.calls) == 4
    assert bot.calls[1] == bot.calls[2]  # failed chunk is retried
    assert len(bot.calls[3]) == 200  # final tail is sent; first chunk was skipped
    assert persisted["alert_delivery_progress"] == {}



@pytest.mark.asyncio
async def test_invalidated_alert_removal_is_persisted_without_new_delivery(monkeypatch):
    persisted = {}

    def fake_set_state(key, value):
        import copy
        persisted[key] = copy.deepcopy(value)

    monkeypatch.setattr(telegram_bot, "set_state", fake_set_state)

    key = "AAAUSDT Futures:15m"
    old_fingerprint = "BUY|100|101|99|104|2|HIGH"
    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids=[123]),
            "active_alerts": {key: old_fingerprint},
            "active_alerts_by_chat": {"123": {key: old_fingerprint}},
            "pending_symbols": set(),
        },
    )
    invalid_frame = SimpleNamespace(
        status="NO_SIGNAL",
        plan=None,
        direction="NEUTRAL",
        score=0,
        quality="HIGH",
    )
    result = SimpleNamespace(
        symbol="AAAUSDT Futures",
        timeframe_analyses={"15m": invalid_frame},
    )

    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")

    assert app.bot_data["active_alerts_by_chat"]["123"] == {}
    assert persisted["active_alerts_by_chat"] == {"123": {}}
    assert persisted["active_alerts"] == {}


@pytest.mark.asyncio
async def test_listing_and_news_delivery_retry_only_the_unconfirmed_recipient(monkeypatch):
    import copy

    persisted = {}
    delivered = []
    failing_chat = {"id": 456}

    monkeypatch.setattr(
        telegram_bot, "get_state",
        lambda key, default=None: copy.deepcopy(persisted.get(key, default)),
    )
    monkeypatch.setattr(
        telegram_bot, "set_state",
        lambda key, value: persisted.__setitem__(key, copy.deepcopy(value)),
    )

    class FakeBot:
        async def send_message(self, *, chat_id, text):
            delivered.append((chat_id, text))
            if chat_id == failing_chat["id"]:
                raise RuntimeError("temporary Telegram failure")

    app = SimpleNamespace(
        bot=FakeBot(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123, 456}),
            "known_listing_urls": set(),
            "news_sent_ids": set(),
        },
    )

    with pytest.raises(RuntimeError, match="temporary Telegram failure"):
        await telegram_bot._send_once_per_recipient(
            app, "known_listing_urls_by_chat", "known_listing_urls",
            "https://binance.example/listing", "new listing",
        )

    assert persisted["known_listing_urls_by_chat"] == {
        "123": ["https://binance.example/listing"],
        "456": [],
    }
    assert "https://binance.example/listing" not in app.bot_data["known_listing_urls"]

    failing_chat["id"] = None
    await telegram_bot._send_once_per_recipient(
        app, "known_listing_urls_by_chat", "known_listing_urls",
        "https://binance.example/listing", "new listing",
    )

    assert delivered == [
        (123, "new listing"),
        (456, "new listing"),
        (456, "new listing"),
    ]
    assert app.bot_data["known_listing_urls"] == {
        "https://binance.example/listing"
    }
    assert persisted["known_listing_urls"] == ["https://binance.example/listing"]

    # The same per-recipient checkpoint mechanism is used for news item IDs.
    delivered.clear()
    await telegram_bot._send_once_per_recipient(
        app, "news_sent_ids_by_chat", "news_sent_ids",
        "news-001", "fresh news",
    )
    assert [chat for chat, _ in delivered] == [123, 456]
    assert app.bot_data["news_sent_ids"] == {"news-001"}


@pytest.mark.asyncio
async def test_proactive_alerts_honor_configured_minimum_signal_score(monkeypatch):
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)
    monkeypatch.setattr(telegram_bot, "_entry_readiness_score", lambda *args: 100)
    monkeypatch.setattr(telegram_bot, "_news_for_result", lambda app, result: [])
    sent = []

    async def fake_send_result(bot, chat_id, result, news, record_timeframes=None):
        sent.append(result.symbol)

    monkeypatch.setattr(telegram_bot, "_send_result", fake_send_result)
    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}, min_signal_score=75),
            "active_alerts": {},
        },
    )

    def make_result(symbol, score):
        now_ms = int(telegram_bot.time.time() * 1000)
        candle = {"timestamp": now_ms - 900_000, "open": 100.2, "high": 101.0,
                  "low": 100.0, "close": 100.8, "volume": 10}
        frame = SimpleNamespace(
            status="ALERT_CANDIDATE",
            plan={
                "entry_low": 100.0, "entry_high": 101.0,
                "stop_loss": 99.0, "take_profit": 104.0, "risk_reward": 2.0,
            },
            direction="BUY", score=score, quality="HIGH",
            chart_data=[candle, candle], live_price=100.5,
        )
        return SimpleNamespace(
            symbol=f"{symbol} Futures",
            timeframe_analyses={"15m": frame},
        )

    await telegram_bot._send_changed_opportunities(
        app,
        [make_result("PASSUSDT", 75), make_result("BELOWUSDT", 74)],
        "active_alerts",
    )

    assert sent == ["PASSUSDT Futures"]
    assert "PASSUSDT Futures:15m" in app.bot_data["active_alerts"]
    assert "BELOWUSDT Futures:15m" not in app.bot_data["active_alerts"]


def test_active_alert_state_tracks_current_allowlist_and_filters_legacy_markets():
    saved = {
        "123": {
            "BTCUSDT Futures:15m": "BUY|futures",
            "ETHUSDT Spot:1h": "BUY|spot",
        },
        "999": {"OLDUSDT Futures:1h": "SELL|old-recipient"},
    }
    legacy = {"BTCUSDT Futures:15m": "BUY|futures"}

    restored = telegram_bot._restore_active_alerts_by_chat(
        saved, legacy, {123, 456},
    )

    assert restored == {
        "123": {"BTCUSDT Futures:15m": "BUY|futures"},
        "456": {},
    }


def test_active_alert_state_legacy_migration_seeds_allowlisted_chats():
    legacy = {"BTCUSDT Futures:15m": "BUY|futures"}

    restored = telegram_bot._restore_active_alerts_by_chat(
        None, legacy, {123, 456},
    )

    assert restored == {
        "123": legacy,
        "456": legacy,
    }


def test_historical_win_rate_text_uses_only_verified_resolved_results(monkeypatch):
    monkeypatch.setattr(
        telegram_bot, "historical_win_rate",
        lambda timeframe, min_sample: {
            "wins": 21, "losses": 9, "sample_size": 30, "win_rate_pct": 70.0,
        },
    )
    text = telegram_bot._historical_rate_text("15m")
    assert "70.0%" in text
    assert "21 نجاح" in text
    assert "ليست احتمالاً" in text


@pytest.mark.asyncio
async def test_scheduled_news_refreshes_trade_context_without_standalone_messages():
    from types import SimpleNamespace

    items = [SimpleNamespace(title="fresh market headline")]

    class NewsClient:
        async def latest(self):
            return items

    class Bot:
        async def send_message(self, **kwargs):
            raise AssertionError("news must not be sent as a standalone message")

    app = SimpleNamespace(
        bot=Bot(),
        bot_data={"news_client": NewsClient(), "news_items": []},
    )
    await telegram_bot.scheduled_news_scan(SimpleNamespace(application=app))
    assert app.bot_data["news_items"] == items


def test_near_complete_setup_is_queued_and_removed_when_confirmed():
    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {
        "timestamp": now_ms - 900_000,
        "open": 100.2, "high": 101.0, "low": 100.0,
        "close": 100.8, "volume": 100,
    }
    frame = SimpleNamespace(
        status="ALERT_CANDIDATE", quality="HIGH", direction="SELL", score=88,
        plan={
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 102.0, "take_profit": 98.0,
            "risk_reward": 2.0, "entry_condition": "wait for retest",
            "invalidation": "15m close above 101",
        },
        chart_data=[dict(candle), dict(candle)], live_price=100.5,
    )
    result = SimpleNamespace(
        symbol="BTCUSDT Futures", timeframe_analyses={"15m": frame},
    )

    waiting = telegram_bot._refresh_waiting_setups([result], {}, 75, now_ms)

    key = "BTCUSDT Futures:15m"
    assert key in waiting
    assert waiting[key]["symbol"] == "BTCUSDT"
    assert waiting[key]["readiness"] == 85
    assert waiting[key]["near_ready_score"] == 95
    assert "اتجاه إغلاق الشمعة لا يؤكد اتجاه الصفقة" in waiting[key]["missing_condition"]

    # The next scan confirms a bearish close while the live Futures price remains in-zone.
    frame.chart_data = [
        dict(candle),
        {**candle, "open": 100.9, "close": 100.7},
    ]
    refreshed = telegram_bot._refresh_waiting_setups([result], waiting, 75, now_ms + 1)
    assert key not in refreshed


def test_waiting_queue_excludes_setups_with_three_missing_soft_conditions():
    now_ms = int(telegram_bot.time.time() * 1000)
    candle = {
        "timestamp": now_ms - 900_000,
        "open": 101.0, "high": 103.0, "low": 102.0,
        "close": 102.5, "volume": 100,
    }
    frame = SimpleNamespace(
        status="ALERT_CANDIDATE", quality="HIGH", direction="SELL", score=88,
        plan={
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 102.0, "take_profit": 98.0,
        },
        chart_data=[dict(candle), dict(candle)], live_price=100.5,
    )
    result = SimpleNamespace(
        symbol="ETHUSDT Futures", timeframe_analyses={"15m": frame},
    )
    waiting = telegram_bot._refresh_waiting_setups([result], {}, 75, now_ms)
    assert "ETHUSDT Futures:15m" not in waiting


def test_waiting_setup_is_removed_when_strategy_is_invalidated():
    now_ms = int(telegram_bot.time.time() * 1000)
    saved = {
        "ETHUSDT Futures:1h": {
            "symbol": "ETHUSDT", "timeframe": "1h", "direction": "BUY",
            "score": 85, "readiness": 60, "missing_condition": "wait",
            "created_at_ms": now_ms, "last_checked_at_ms": now_ms,
        },
    }
    invalid = SimpleNamespace(
        status="NO_SIGNAL", quality="HIGH", direction="NEUTRAL",
        score=0, plan=None,
    )
    result = SimpleNamespace(
        symbol="ETHUSDT Futures", timeframe_analyses={"1h": invalid},
    )

    refreshed = telegram_bot._refresh_waiting_setups([result], saved, 75, now_ms)

    assert refreshed == {}


@pytest.mark.asyncio
async def test_waiting_command_shows_pending_setups_only_to_authorized_chat():
    replies = []

    class Message:
        async def reply_text(self, text):
            replies.append(text)

    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=123),
        effective_message=Message(),
    )
    context = SimpleNamespace(application=SimpleNamespace(bot_data={
        "settings": SimpleNamespace(allowed_chat_ids={123}),
        "waiting_setups": {
            "BTCUSDT Futures:15m": {
                "symbol": "BTCUSDT", "timeframe": "15m", "direction": "BUY",
                "score": 88, "readiness": 80,
                "missing_condition": "انتظار: السعر الحالي خرج من منطقة الدخول",
            },
        },
    }))

    await telegram_bot.waiting(update, context)

    assert len(replies) == 1
    assert "BTCUSDT" in replies[0]
    assert "لن تُرسل كصفقات إلا بعد اكتمال الشروط" in replies[0]
    assert "شرط أو شرطان فقط" in replies[0]


@pytest.mark.asyncio
async def test_scheduled_scan_rechecks_queued_symbols_outside_rotating_batch(monkeypatch):
    checked = []

    async def fake_batch(client, settings, cursor, batch_size, engine_registry=None):
        return [], cursor, [("futures", "BTCUSDT")]

    async def fake_analyze(client, symbol, min_score, settings):
        checked.append(symbol)
        return SimpleNamespace(symbol=f"{symbol} Futures", timeframe_analyses={})

    async def fake_send(app, results, active_key):
        return None

    monkeypatch.setattr(telegram_bot, "scan_market_universe_batch", fake_batch)
    monkeypatch.setattr(telegram_bot, "analyze_crypto", fake_analyze)
    monkeypatch.setattr(telegram_bot, "_send_changed_opportunities", fake_send)
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)

    queued = {
        "BTCUSDT Futures:15m": {
            "symbol": "BTCUSDT", "timeframe": "15m", "direction": "BUY",
            "score": 88, "readiness": 60, "missing_condition": "wait",
            "created_at_ms": 1, "last_checked_at_ms": 1,
        },
    }
    app = SimpleNamespace(bot_data={
        "settings": SimpleNamespace(
            min_signal_score=75, crypto_symbols_per_cycle=15,
            scan_worker_count=15, analysis_timeout_seconds=12,
        ),
        "market_client": object(),
        "crypto_scan_cursor": 0,
        "crypto_universe_size": 0,
        "known_market_symbols": set(),
        "waiting_setups": queued,
        "scan_lock": asyncio.Lock(),
        "engine_registry": EngineRegistry(),
    })

    await telegram_bot.scheduled_scan(SimpleNamespace(application=app))

    assert checked == ["BTCUSDT"]
    assert app.bot_data["waiting_setups"] == queued
    registry = app.bot_data["engine_registry"]
    role_stats = {row["name"]: row for row in registry.snapshot()}
    for role in ("coordinator", "waiting_rechecker", "quality_monitor"):
        assert role_stats[role]["runs"] == 1
        assert role_stats[role]["successes"] == 1
        assert role_stats[role]["failures"] == 0



@pytest.mark.asyncio
async def test_engines_command_reports_all_twenty_two_roles_to_authorized_chat():
    from holm.engine_runtime import EngineRegistry

    replies = []

    class Message:
        async def reply_text(self, text):
            replies.append(text)

    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=123),
        effective_message=Message(),
    )
    registry = EngineRegistry()
    context = SimpleNamespace(application=SimpleNamespace(bot_data={
        "settings": SimpleNamespace(allowed_chat_ids={123}),
        "engine_registry": registry,
    }))

    await telegram_bot.engines(update, context)

    report = "\n".join(replies)
    assert "أدوار Holm الـ22 (15 ماسحاً + 7 مساندة)" in report
    assert "major_liquidity" in report
    assert "high_volatility" in report
    assert "discovery_13" in report
    assert "self_healing" in report
    assert "READ_ONLY" in report
    assert "متوسط" in report
    assert "نشط" in report



@pytest.mark.asyncio
async def test_waiting_rechecks_are_parallel_but_respect_worker_limit(monkeypatch):
    active = 0
    peak = 0
    checked = []

    async def fake_batch(client, settings, cursor, batch_size, engine_registry=None):
        return [], cursor, [("futures", f"{symbol}USDT") for symbol in ("AAA", "BBB", "CCC", "DDD")]

    async def fake_analyze(client, symbol, min_score, settings):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        checked.append(symbol)
        await asyncio.sleep(0.01)
        active -= 1
        return SimpleNamespace(symbol=f"{symbol} Futures", timeframe_analyses={})

    async def fake_send(app, results, active_key):
        return None

    monkeypatch.setattr(telegram_bot, "scan_market_universe_batch", fake_batch)
    monkeypatch.setattr(telegram_bot, "analyze_crypto", fake_analyze)
    monkeypatch.setattr(telegram_bot, "_send_changed_opportunities", fake_send)
    monkeypatch.setattr(telegram_bot, "set_state", lambda *args, **kwargs: None)

    queued = {
        f"{symbol} Futures:15m": {
            "symbol": symbol, "timeframe": "15m", "direction": "BUY",
            "score": 85, "readiness": 60, "missing_condition": "wait",
            "created_at_ms": 1, "last_checked_at_ms": 1,
        }
        for symbol in ("AAA", "BBB", "CCC", "DDD")
    }
    app = SimpleNamespace(bot_data={
        "settings": SimpleNamespace(
            min_signal_score=75, crypto_symbols_per_cycle=15,
            scan_worker_count=2, analysis_timeout_seconds=12,
        ),
        "market_client": object(),
        "crypto_scan_cursor": 0,
        "crypto_universe_size": 0,
        "known_market_symbols": set(),
        "waiting_setups": queued,
        "scan_lock": asyncio.Lock(),
        "engine_registry": EngineRegistry(),
    })

    await telegram_bot.scheduled_scan(SimpleNamespace(application=app))

    assert set(checked) == {"AAA", "BBB", "CCC", "DDD"}
    assert 1 < peak <= 2
