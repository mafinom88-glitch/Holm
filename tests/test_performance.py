from types import SimpleNamespace

import pytest

from holm.performance import due_reports, evaluate_setup, finish_report, record_report


def _report(**changes):
    base = {
        "id": 1, "chat_id": 7, "symbol": "BTCUSDT", "market": "futures",
        "timeframe": "15m", "direction": "BUY", "entry_low": 100.0,
        "entry_high": 101.0, "stop_loss": 98.0, "take_profit": 105.0,
        "sent_at_ms": 0,
    }
    return {**base, **changes}


def test_evaluate_setup_requires_entry_before_counting_target():
    candles = [
        {"timestamp": 900_000, "open": 102, "high": 106, "low": 102, "close": 105},
    ]
    assert evaluate_setup(candles, _report(), 1_800_000) == (
        "NO_ENTRY", "لم يصل السعر إلى منطقة الدخول خلال فترة التقييم"
    )


def test_evaluate_setup_counts_target_after_entry_on_later_closed_bar():
    candles = [
        {"timestamp": 900_000, "open": 102, "high": 103, "low": 100, "close": 101},
        {"timestamp": 1_800_000, "open": 101, "high": 106, "low": 100, "close": 105},
    ]
    assert evaluate_setup(candles, _report(), 2_700_000)[0] == "WIN"


def test_evaluate_setup_counts_stop_after_entry():
    candles = [
        {"timestamp": 900_000, "open": 102, "high": 103, "low": 100, "close": 101},
        {"timestamp": 1_800_000, "open": 101, "high": 102, "low": 97, "close": 98},
    ]
    assert evaluate_setup(candles, _report(), 2_700_000)[0] == "LOSS"


def test_evaluate_setup_marks_same_bar_entry_and_exit_ambiguous():
    candles = [
        {"timestamp": 900_000, "open": 102, "high": 106, "low": 100, "close": 105},
    ]
    assert evaluate_setup(candles, _report(), 1_800_000)[0] == "AMBIGUOUS"


def test_evaluate_setup_marks_both_exit_levels_same_bar_ambiguous():
    candles = [
        {"timestamp": 900_000, "open": 102, "high": 103, "low": 100, "close": 101},
        {"timestamp": 1_800_000, "open": 101, "high": 106, "low": 97, "close": 102},
    ]
    assert evaluate_setup(candles, _report(), 2_700_000)[0] == "AMBIGUOUS"


def test_reports_are_due_once_and_completed_records_are_not_returned(tmp_path):
    db = str(tmp_path / "holm.sqlite3")
    record_report(
        chat_id=7, symbol="BTCUSDT", market="futures", timeframe="15m",
        direction="BUY",
        plan={"entry_low": 100, "entry_high": 101, "stop_loss": 98, "take_profit": 105},
        sent_at_ms=0, db_path=db,
    )
    assert len(due_reports(86_400_000, db_path=db)) == 1
    finish_report(1, "WIN", "target", 86_400_000, db_path=db)
    assert due_reports(172_800_000, db_path=db) == []


def test_evaluate_setup_includes_bar_when_report_sent_at_bar_boundary():
    candles = [
        {"timestamp": 0, "open": 102, "high": 103, "low": 100, "close": 101},
        {"timestamp": 900_000, "open": 101, "high": 106, "low": 100, "close": 105},
    ]
    report = _report(sent_at_ms=0)
    assert evaluate_setup(candles, report, 1_800_000)[0] == "WIN"


def test_evaluate_setup_waits_when_no_full_candle_has_closed():
    assert evaluate_setup([], _report(), 86_400_000)[0] == "PENDING"


@pytest.mark.asyncio
async def test_performance_results_remain_pending_until_summary_delivery(monkeypatch):
    import holm.telegram_bot as telegram_bot

    report = {
        "id": 42, "chat_id": 7, "symbol": "BTCUSDT", "market": "futures",
        "timeframe": "15m", "direction": "BUY",
    }
    monkeypatch.setattr(telegram_bot, "due_reports", lambda now_ms: [report])
    monkeypatch.setattr(
        telegram_bot, "evaluate_setup", lambda candles, item, now_ms: ("WIN", "target")
    )
    finished = []
    monkeypatch.setattr(
        telegram_bot, "finish_report",
        lambda *args, **kwargs: finished.append(args),
    )

    class MarketClient:
        async def futures_klines(self, symbol, interval, limit):
            return []

        @staticmethod
        def normalize_klines(rows):
            return []

    class Bot:
        async def send_message(self, **kwargs):
            raise RuntimeError("temporary Telegram outage")

    app = SimpleNamespace(
        bot=Bot(),
        bot_data={"market_client": MarketClient()},
    )
    await telegram_bot.scheduled_performance_review(
        SimpleNamespace(application=app)
    )

    assert finished == []


@pytest.mark.asyncio
async def test_performance_results_are_finished_after_summary_delivery(monkeypatch):
    import holm.telegram_bot as telegram_bot

    report = {
        "id": 43, "chat_id": 7, "symbol": "BTCUSDT", "market": "futures",
        "timeframe": "15m", "direction": "BUY",
    }
    monkeypatch.setattr(telegram_bot, "due_reports", lambda now_ms: [report])
    monkeypatch.setattr(
        telegram_bot, "evaluate_setup", lambda candles, item, now_ms: ("WIN", "target")
    )
    finished = []
    monkeypatch.setattr(
        telegram_bot, "finish_report",
        lambda *args, **kwargs: finished.append(args),
    )

    class MarketClient:
        async def futures_klines(self, symbol, interval, limit):
            return []

        @staticmethod
        def normalize_klines(rows):
            return []

    class Bot:
        async def send_message(self, **kwargs):
            assert "نجاح: 1" in kwargs["text"]

    app = SimpleNamespace(
        bot=Bot(),
        bot_data={"market_client": MarketClient()},
    )
    await telegram_bot.scheduled_performance_review(
        SimpleNamespace(application=app)
    )

    assert len(finished) == 1
    assert finished[0][0] == 43


def test_application_state_survives_reopening_database(tmp_path):
    from holm.performance import get_state, set_state

    db = str(tmp_path / "holm.sqlite3")
    state = {"BTCUSDT:1h": "BUY|100|99|102", "ETHUSDT:15m": "SELL|50|52|47"}
    set_state("active_alerts", state, db_path=db)

    # A separate read simulates a fresh process after a container restart.
    assert get_state("active_alerts", {}, db_path=db) == state
    assert get_state("missing", {"cursor": 0}, db_path=db) == {"cursor": 0}


def test_application_state_replaces_old_value_atomically(tmp_path):
    from holm.performance import get_state, set_state

    db = str(tmp_path / "holm.sqlite3")
    set_state("crypto_scan_cursor", 12, db_path=db)
    set_state("crypto_scan_cursor", 24, db_path=db)

    assert get_state("crypto_scan_cursor", 0, db_path=db) == 24



def test_historical_win_rate_is_hidden_until_thirty_decisive_results(tmp_path):
    from holm.performance import historical_win_rate

    db = str(tmp_path / "holm.sqlite3")
    plan = {
        "entry_low": 100, "entry_high": 100,
        "stop_loss": 98, "take_profit": 104,
    }
    for index in range(29):
        record_report(
            chat_id=7, symbol="BTCUSDT", market="futures", timeframe="15m",
            direction="BUY", plan=plan, sent_at_ms=index, db_path=db,
        )
        finish_report(
            index + 1, "WIN" if index < 20 else "LOSS", "test", index + 1,
            db_path=db,
        )

    insufficient = historical_win_rate("15m", min_sample=30, db_path=db)
    assert insufficient["sample_size"] == 29
    assert insufficient["win_rate_pct"] is None

    sufficient = historical_win_rate("15m", min_sample=29, db_path=db)
    assert sufficient == {
        "wins": 20, "losses": 9, "sample_size": 29, "win_rate_pct": 69.0,
    }
