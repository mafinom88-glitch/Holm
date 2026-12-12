from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = "/data/holm.sqlite3"


def _connect(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("""
        CREATE TABLE IF NOT EXISTS reported_setups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            symbol TEXT NOT NULL,
            market TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            direction TEXT NOT NULL,
            entry_low REAL NOT NULL,
            entry_high REAL NOT NULL,
            stop_loss REAL NOT NULL,
            take_profit REAL NOT NULL,
            sent_at_ms INTEGER NOT NULL,
            checked_at_ms INTEGER,
            outcome TEXT,
            detail TEXT
        )
    """)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_reported_setups_due "
        "ON reported_setups(outcome, sent_at_ms)"
    )
    return connection


def record_report(
    *, chat_id: int, symbol: str, market: str, timeframe: str,
    direction: str, plan: dict[str, Any], sent_at_ms: int,
    db_path: str = DEFAULT_DB_PATH,
) -> None:
    values = (
        chat_id, symbol, market, timeframe, direction,
        float(plan["entry_low"]), float(plan["entry_high"]),
        float(plan["stop_loss"]), float(plan["take_profit"]), sent_at_ms,
    )
    with _connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO reported_setups (
                chat_id, symbol, market, timeframe, direction,
                entry_low, entry_high, stop_loss, take_profit, sent_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )


def due_reports(
    now_ms: int, *, age_ms: int = 86_400_000,
    db_path: str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    with _connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT * FROM reported_setups
            WHERE outcome IS NULL AND sent_at_ms <= ?
            ORDER BY sent_at_ms, id
            """,
            (now_ms - age_ms,),
        ).fetchall()
    return [dict(row) for row in rows]


def finish_report(
    report_id: int, outcome: str, detail: str, checked_at_ms: int,
    *, db_path: str = DEFAULT_DB_PATH,
) -> None:
    if outcome not in {"WIN", "LOSS", "AMBIGUOUS", "NO_ENTRY", "NO_EXIT"}:
        raise ValueError(f"Unsupported outcome: {outcome}")
    with _connect(db_path) as connection:
        connection.execute(
            """
            UPDATE reported_setups
            SET outcome = ?, detail = ?, checked_at_ms = ?
            WHERE id = ? AND outcome IS NULL
            """,
            (outcome, detail, checked_at_ms, report_id),
        )


def evaluate_setup(
    candles: list[dict[str, float | int]], report: dict[str, Any],
    now_ms: int,
) -> tuple[str, str]:
    """Evaluate closed candles after report time without guessing ambiguous OHLC order."""
    timeframe_ms = {
        "15m": 900_000, "1h": 3_600_000,
        "4h": 14_400_000, "1d": 86_400_000,
    }[str(report["timeframe"])]
    sent_at_ms = int(report["sent_at_ms"])
    first_full_bar_ms = ((sent_at_ms + timeframe_ms - 1) // timeframe_ms) * timeframe_ms
    bars = [
        candle for candle in candles
        if first_full_bar_ms <= int(candle["timestamp"])
        and int(candle["timestamp"]) + timeframe_ms <= now_ms
    ]
    bars.sort(key=lambda candle: int(candle["timestamp"]))
    if not bars:
        return "PENDING", "بانتظار إغلاق شمعة كاملة بعد إرسال التقرير"

    direction = str(report["direction"]).upper()
    entry_low, entry_high = float(report["entry_low"]), float(report["entry_high"])
    stop, target = float(report["stop_loss"]), float(report["take_profit"])
    entered = False

    for candle in bars:
        high, low = float(candle["high"]), float(candle["low"])
        if not entered:
            if high < entry_low or low > entry_high:
                continue
            entered = True
            # OHLC cannot reveal whether entry or exit was touched first in one bar.
            stop_hit = low <= stop if direction == "BUY" else high >= stop
            target_hit = high >= target if direction == "BUY" else low <= target
            if stop_hit or target_hit:
                return (
                    "AMBIGUOUS",
                    "منطقة الدخول ومستوى خروج لُمسا في الشمعة نفسها؛ ترتيب الحركة غير معروف",
                )
            continue

        stop_hit = low <= stop if direction == "BUY" else high >= stop
        target_hit = high >= target if direction == "BUY" else low <= target
        if stop_hit and target_hit:
            return "AMBIGUOUS", "وقف الخسارة والهدف لُمسا في الشمعة نفسها؛ لا يمكن تحديد الأول"
        if target_hit:
            return "WIN", "وصل السعر إلى الهدف بعد تحقق لمس منطقة الدخول"
        if stop_hit:
            return "LOSS", "وصل السعر إلى وقف الخسارة بعد تحقق لمس منطقة الدخول"

    if not entered:
        return "NO_ENTRY", "لم يصل السعر إلى منطقة الدخول خلال فترة التقييم"
    return (
        "NO_EXIT",
        "تحققت منطقة الدخول لكن لم يصل السعر إلى الهدف أو وقف الخسارة خلال فترة التقييم",
    )



def get_state(key: str, default: Any = None, *, db_path: str = DEFAULT_DB_PATH) -> Any:
    """Read durable scanner state from the same persistent SQLite database."""
    import json

    with _connect(db_path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL
            )
            """
        )
        row = connection.execute(
            "SELECT value FROM app_state WHERE key = ?", (key,)
        ).fetchone()
    if row is None:
        return default
    try:
        return json.loads(str(row["value"]))
    except (TypeError, ValueError):
        return default


def set_state(key: str, value: Any, *, db_path: str = DEFAULT_DB_PATH) -> None:
    """Atomically persist JSON-compatible scanner state."""
    import json
    import time

    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    with _connect(db_path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO app_state (key, value, updated_at_ms)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at_ms = excluded.updated_at_ms
            """,
            (key, encoded, int(time.time() * 1000)),
        )


def delete_state(key: str, *, db_path: str = DEFAULT_DB_PATH) -> None:
    """Delete one obsolete state key without touching reports or other state."""
    with _connect(db_path) as connection:
        connection.execute("DELETE FROM app_state WHERE key = ?", (key,))


def historical_win_rate(
    timeframe: str, *, min_sample: int = 30,
    db_path: str = DEFAULT_DB_PATH,
) -> dict[str, int | float | None]:
    """Return a timeframe-level win rate only after enough decisive outcomes exist."""
    if timeframe not in {"15m", "1h", "4h", "1d"}:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    with _connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT
                SUM(CASE WHEN outcome = 'WIN' THEN 1 ELSE 0 END) AS wins,
                SUM(CASE WHEN outcome = 'LOSS' THEN 1 ELSE 0 END) AS losses
            FROM reported_setups
            WHERE market = 'futures' AND timeframe = ?
              AND outcome IN ('WIN', 'LOSS')
            """,
            (timeframe,),
        ).fetchone()
    wins = int(row["wins"] or 0)
    losses = int(row["losses"] or 0)
    sample_size = wins + losses
    rate = (wins / sample_size * 100.0) if sample_size >= min_sample else None
    return {
        "wins": wins,
        "losses": losses,
        "sample_size": sample_size,
        "win_rate_pct": round(rate, 1) if rate is not None else None,
    }
