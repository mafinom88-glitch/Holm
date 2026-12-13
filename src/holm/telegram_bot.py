from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from typing import Any

from telegram import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CommandHandler, ContextTypes, TypeHandler

from holm.chart import render_chart
from holm.config import Settings
from holm.engine_runtime import EngineRegistry, SelfHealingEngine, record_analysis_validators
from holm.market_data import BinancePublicClient
from holm.news import FinnhubNewsClient, NewsItem, fresh_news
from holm.performance import (
    delete_state,
    due_reports,
    evaluate_setup,
    finish_report,
    get_state,
    historical_win_rate,
    record_report,
    set_state,
)
from holm.safety import safety_status
from holm.scanner import (
    analyze_crypto,
    scan_market_universe_batch,
)

log = logging.getLogger(__name__)

_DIRECTION_AR = {"BUY": "شراء", "SELL": "بيع", "NEUTRAL": "محايد"}
_QUALITY_AR = {
    "HIGH": "مرتفعة", "MEDIUM": "متوسطة", "LOW": "منخفضة",
    "INSUFFICIENT_DATA": "بيانات غير كافية", "STALE_DATA": "بيانات قديمة",
    "FUTURE_DATA": "توقيت غير صالح", "DATA_ERROR": "تعذر جلب البيانات",
    "INVALID_DATA": "بيانات غير صالحة", "NO_DATA": "غير متاح",
}
_STATUS_AR = {"ALERT_CANDIDATE": "فرصة محتملة", "NO_SIGNAL": "لا توجد إشارة"}
_TIMEFRAME_AR = {"15m": "15 دقيقة", "1h": "ساعة", "4h": "4 ساعات", "1d": "يومي"}


_TIMEFRAME_SECONDS = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
_ASSET_NAMES = {
    "BTC": "Bitcoin", "ETH": "Ethereum", "BNB": "BNB", "SOL": "Solana",
    "XRP": "XRP", "ADA": "Cardano", "DOGE": "Dogecoin", "AIA": "AIA",
}
_CRYPTO_QUOTES = ("USDT", "USDC", "FDUSD", "BUSD", "TUSD", "BTC", "ETH", "BNB")


def _market_identity(result) -> tuple[str, str, str]:
    """Return a safe display name, exact symbol, and venue label."""
    raw = str(result.symbol)
    match = re.match(r"^(.*?)\s+Futures$", raw, re.IGNORECASE)
    if not match:
        return raw, raw, "نوع السوق غير محدد"
    normalized = match.group(1).strip().upper()
    quote = next(
        (q for q in _CRYPTO_QUOTES if normalized.endswith(q) and len(normalized) > len(q)),
        "",
    )
    base = normalized[:-len(quote)] if quote else normalized
    name = _ASSET_NAMES.get(base, base)
    return f"{name} ({base})", normalized, "Binance USD-M Futures"


def _entry_readiness(item, timeframe: str, now_ms: int | None = None) -> str:
    """Only call an entry ready after a closed confirmation candle and a live in-zone price."""
    plan = item.plan
    if not plan:
        return "لا دخول: لا توجد خطة مكتملة لهذا الفريم."
    candles = getattr(item, "chart_data", None) or []
    if len(candles) < 2:
        return "انتظار: لا توجد شموع كافية لتأكيد جاهزية الدخول."
    seconds = _TIMEFRAME_SECONDS[timeframe]
    current_ms = int(time.time() * 1000) if now_ms is None else now_ms
    entry_low, entry_high = float(plan["entry_low"]), float(plan["entry_high"])
    closed = next(
        (candle for candle in reversed(candles)
         if int(candle.get("timestamp", 0)) + seconds * 1000 <= current_ms),
        None,
    )
    if closed is None:
        return "انتظار: يجب إغلاق شمعة مؤكدة على هذا الفريم أولاً."
    live_price = getattr(item, "live_price", None)
    if live_price is None:
        return "انتظار: لم تتوفر قراءة سعر لحظية؛ لا يمكن تأكيد جاهزية الدخول الآن."
    current_price = float(live_price)
    close = float(closed["close"])
    touched = float(closed["low"]) <= entry_high and float(closed["high"]) >= entry_low
    close_inside = entry_low <= close <= entry_high
    bullish = float(closed["close"]) > float(closed["open"])
    bearish = float(closed["close"]) < float(closed["open"])
    confirmed = touched and close_inside and (
        bullish if item.direction == "BUY" else bearish
    )
    price_inside = entry_low <= current_price <= entry_high
    if confirmed and price_inside:
        return (
            "جاهزة الآن وفق آخر شمعة مغلقة؛ السعر ما زال داخل منطقة الدخول. "
            "تحقق من السعر لحظة اتخاذ القرار."
        )
    if not touched:
        return "انتظار: لم تعد الشمعة المغلقة تختبر منطقة الدخول؛ انتظر إعادة الاختبار."
    if not price_inside:
        return "انتظار: السعر الحالي خرج من منطقة الدخول؛ انتظر إعادة اختبار جديدة ولا تطارد السعر."
    if not close_inside or not (bullish if item.direction == "BUY" else bearish):
        side = "صاعداً" if item.direction == "BUY" else "هابطاً"
        return f"انتظار: نحتاج إغلاقاً {side} مؤكداً داخل منطقة الدخول."
    return "انتظار: لم يكتمل تأكيد الدخول؛ انتظر إغلاقاً جديداً داخل المنطقة."


def _entry_readiness_score(item, timeframe: str, now_ms: int | None = None) -> int:
    """Score completion of entry conditions, never probability of profit."""
    plan = item.plan
    if not plan:
        return 0
    score = 10  # A valid, risk-defined plan exists.
    candles = getattr(item, "chart_data", None) or []
    if len(candles) < 2:
        return score
    seconds = _TIMEFRAME_SECONDS[timeframe]
    current_ms = int(time.time() * 1000) if now_ms is None else now_ms
    closed = next(
        (candle for candle in reversed(candles)
         if int(candle.get("timestamp", 0)) + seconds * 1000 <= current_ms),
        None,
    )
    if closed is None:
        return score
    score += 15  # A fully closed confirmation candle is available.
    live_price = getattr(item, "live_price", None)
    if live_price is not None:
        score += 10  # A current Futures price is available.
    entry_low, entry_high = float(plan["entry_low"]), float(plan["entry_high"])
    low, high = float(closed["low"]), float(closed["high"])
    close, open_price = float(closed["close"]), float(closed["open"])
    touched = low <= entry_high and high >= entry_low
    if touched:
        score += 15
    close_inside = entry_low <= close <= entry_high
    if close_inside:
        score += 15
    directional = close > open_price if item.direction == "BUY" else close < open_price
    if directional:
        score += 15
    if live_price is not None and entry_low <= float(live_price) <= entry_high:
        score += 20
    return score


 
def _confirmed_trade_levels(
    item, timeframe: str, now_ms: int | None = None
) -> dict | None:
    """Return entry/SL/TP only when the setup is actionable at the live price."""
    readiness = (
        _entry_readiness_score(item, timeframe)
        if now_ms is None
        else _entry_readiness_score(item, timeframe, now_ms)
    )
    if readiness != 100:
        return None
    plan = getattr(item, "plan", None)
    live_price = getattr(item, "live_price", None)
    if not plan or live_price is None:
        return None
    try:
        entry = float(live_price)
        stop = float(plan["stop_loss"])
        target = float(plan["take_profit"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not all(map(lambda value: value > 0 and value < float("inf"), (entry, stop, target))):
        return None
    if item.direction == "BUY":
        valid_geometry = stop < entry < target
    elif item.direction == "SELL":
        valid_geometry = target < entry < stop
    else:
        return None
    if not valid_geometry:
        return None
    risk = abs(entry - stop)
    reward = abs(target - entry)
    risk_reward = reward / risk if risk > 0 else 0.0
    if risk_reward < 1.5:
        return None
    return {
        **plan,
        "entry": entry,
        "entry_low": entry,
        "entry_high": entry,
        "stop_loss": stop,
        "take_profit": target,
        "risk_reward": round(risk_reward, 2),
    }


def _historical_rate_text(timeframe: str | None = None) -> str:
    if timeframe is None:
        return (
            "نسبة النجاح التاريخية: غير متاحة دون تحديد فريم؛ لا نخمّن النسبة. "
            "قوة التحليل ليست احتمال ربح."
        )
    try:
        stats = historical_win_rate(timeframe, min_sample=30)
    except Exception:
        log.exception("Could not calculate historical win rate for %s", timeframe)
        stats = {"wins": 0, "losses": 0, "sample_size": 0, "win_rate_pct": None}
    sample = int(stats["sample_size"] or 0)
    rate = stats["win_rate_pct"]
    if rate is None:
        return (
            f"نسبة النجاح التاريخية العامة لفريم {_TIMEFRAME_AR[timeframe]}: غير متاحة "
            f"(النتائج المحسومة {sample}/30 على الأقل). "
            "قوة التحليل ليست احتمال ربح."
        )
    return (
        f"نسبة النجاح التاريخية العامة لفريم {_TIMEFRAME_AR[timeframe]}: {rate:.1f}% "
        f"({stats['wins']} نجاح من {sample} نتيجة محسومة؛ الخسائر {stats['losses']}). "
        "هذه إحصائية تاريخية وليست احتمالاً مضموناً للصفقة الحالية. "
        "قوة التحليل ليست احتمال ربح."
    )


async def _log_incoming_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Record receipt without logging message text, chat IDs, or bot-token URLs."""
    message = update.effective_message
    message_type = type(message).__name__ if message is not None else "no_message"
    log.info(
        "Received Telegram update: update_id=%s message_type=%s",
        update.update_id,
        message_type,
    )


def _authorized(update: Update, settings: Settings) -> bool:
    chat = update.effective_chat
    allowed = settings.allowed_chat_ids
    if allowed and chat and chat.id in allowed:
        return True
    # Command handlers otherwise return silently, making a chat-ID mismatch
    # indistinguishable from a bot that never received the Telegram update.
    log.warning(
        "Rejected Telegram command: chat_id=%s allowlist_size=%d",
        getattr(chat, "id", None),
        len(allowed),
    )
    return False


def _translate_line(line: str) -> str:
    timeframe_prefix = re.match(r"^(15m|1h|4h|1d):\s*(.*)$", line)
    if timeframe_prefix:
        timeframe = _TIMEFRAME_AR[timeframe_prefix.group(1)]
        detail = timeframe_prefix.group(2)
        if "direction conflicts with the 1h view" in detail:
            return f"اتجاه فريم {timeframe} يخالف قراءة فريم الساعة"
        return f"{timeframe}: {_translate_line(detail)}"
    replacements = (
        (
            "15m, 1h, 4h and 1d timeframes align on",
            "الأطر الزمنية 15 دقيقة وساعة و4 ساعات ويومي متوافقة على",
        ),
        ("Short-term mean alignment supports BUY", "توافق المتوسطات قصيرة الأجل يدعم الصعود"),
        ("Short-term mean alignment supports SELL", "توافق المتوسطات قصيرة الأجل يدعم الهبوط"),
        (
            "Swing structure shows higher highs and higher lows",
            "بنية القمم والقيعان تُظهر قمماً وقيعاناً أعلى",
        ),
        (
            "Swing structure shows lower highs and lower lows",
            "بنية القمم والقيعان تُظهر قمماً وقيعاناً أدنى",
        ),
        ("Close broke above prior 19-candle range", "الإغلاق اخترق أعلى نطاق الشموع الـ19 السابقة"),
        ("Close broke below prior 19-candle range", "الإغلاق كسر أسفل نطاق الشموع الـ19 السابقة"),
        ("Volume exceeds recent average by 50%", "الحجم تجاوز متوسطه الأخير بنسبة 50%"),
        (
            "Possible sell-side liquidity sweep and reclaim",
            "احتمال سحب سيولة بيعية ثم استعادة المستوى",
        ),
        (
            "Possible buy-side liquidity sweep and rejection",
            "احتمال سحب سيولة شرائية ثم رفض المستوى",
        ),
        ("No confirmed close beyond the recent range", "لا يوجد إغلاق مؤكد خارج النطاق الأخير"),
        ("No material volume expansion", "لا يوجد ارتفاع واضح في حجم التداول"),
        (
            "Swing structure does not fully confirm direction",
            "بنية القمم والقيعان لا تؤكد الاتجاه بالكامل",
        ),
        (
            "Multi-timeframe directions are not fully aligned; no signal",
            "الأطر الزمنية غير متوافقة بالكامل؛ لا تصدر إشارة",
        ),
        (
            "Daily and intraday timeframes are not fully aligned; no signal",
            "الفريم اليومي والفريمات الأقصر غير متوافقة؛ لا تصدر إشارة",
        ),
        ("Multi-timeframe quality threshold not met", "شروط جودة توافق الأطر الزمنية غير مستوفاة"),
        (
            "Quality threshold not met; no trade signal",
            "لم يتم بلوغ حد الجودة المطلوب؛ لا توجد إشارة",
        ),
        (
            "Probabilistic analysis, not a guarantee or execution instruction",
            "هذا تحليل احتمالي وليس ضماناً للربح أو تعليمات تنفيذ",
        ),
        (
            "Wait for a retest of the bullish FVG and a bullish close from the zone",
            "انتظر إعادة اختبار فجوة القيمة العادلة الصاعدة ثم إغلاقاً صاعداً من المنطقة",
        ),
        (
            "Wait for a retest of the bearish FVG and a bearish close from the zone",
            "انتظر إعادة اختبار فجوة القيمة العادلة الهابطة ثم إغلاقاً هابطاً من المنطقة",
        ),
        ("next confirmed swing-high liquidity", "منطقة السيولة عند القمة الهيكلية المؤكدة التالية"),
        ("next confirmed swing-low liquidity", "منطقة السيولة عند القاع الهيكلي المؤكد التالي"),
        (
            "2R measured projection; no confirmed external swing target",
            "هدف إسقاط محسوب عند 2R؛ لا توجد قمة أو قاع خارجي مؤكد",
        ),

        (
            "No valid unfilled FVG retest plan with structural risk and at least 1.5R",
            "لا توجد خطة إعادة اختبار FVG صالحة بمخاطرة هيكلية وعائد/مخاطرة لا يقل عن 1.5",
        ),
    )
    for source, translated in replacements:
        if line.startswith(source):
            line = line.replace(source, translated, 1)
            break
    fvg = re.match(r"Candidate (bullish|bearish) FVG ([\d.eE+-]+)-([\d.eE+-]+); (.*)", line)
    if fvg:
        side = "صاعد" if fvg.group(1) == "bullish" else "هابط"
        state = (
            "السعر داخل المنطقة"
            if fvg.group(4) == "price is inside zone"
            else "المنطقة لم تُختبر بعد"
        )
        return f"منطقة فجوة قيمة عادلة (FVG) {side} بين {fvg.group(2)} و{fvg.group(3)}؛ {state}"
    selected_fvg = re.match(
        r"^Selected (bullish|bearish) FVG ([\d.eE+-]+)-([\d.eE+-]+); used as the entry zone$",
        line,
    )
    if selected_fvg:
        side = "صاعدة" if selected_fvg.group(1) == "bullish" else "هابطة"
        return (
            f"فجوة FVG {side} المختارة للخطة بين "
            f"{selected_fvg.group(2)} و{selected_fvg.group(3)}؛ "
            "وهي نفسها منطقة الدخول"
        )
    invalidation = re.match(
        r"^(15m|1h|4h|1d) close (below|above) ([\d.eE+-]+)"
        r"(?: invalidates this setup)?$",
        line,
    )
    if invalidation:
        frame = _TIMEFRAME_AR[invalidation.group(1)]
        relation = "أسفل" if invalidation.group(2) == "below" else "أعلى"
        return f"إغلاق فريم {frame} {relation} {invalidation.group(3)} يبطل السيناريو"
    if line.startswith("Latest ") and " candle is stale" in line:
        return "بيانات الشموع قديمة: " + line
    if line.startswith("Not enough "):
        return "بيانات غير كافية على " + line.removeprefix("Not enough ")
    return line


def _render(result, news_items: list[NewsItem] | None = None) -> str:
    asset_name, symbol, market_name = _market_identity(result)
    report = [
        f"تحليل Holm متعدد الأطر — {symbol}",
        f"اسم الأصل: {asset_name}",
        f"الرمز: {symbol}",
        f"السوق: {market_name}",
    ]
    timeframe_analyses = getattr(result, "timeframe_analyses", {})
    if timeframe_analyses:
        for timeframe in ("15m", "1h", "4h", "1d"):
            item = timeframe_analyses[timeframe]
            label = _TIMEFRAME_AR[timeframe]
            direction = _DIRECTION_AR.get(item.direction, item.direction)
            confirmed_levels = _confirmed_trade_levels(item, timeframe)
            status = (
                "فرصة مؤكدة وجاهزة للدخول الآن"
                if confirmed_levels
                else "فرصة قيد الانتظار — لن تُرسل كتنبيه تداول"
                if item.status == "ALERT_CANDIDATE" and item.plan
                else "تعذر تقييم هذا الفريم"
                if item.quality in {
                    "INSUFFICIENT_DATA", "STALE_DATA", "FUTURE_DATA",
                    "DATA_ERROR", "INVALID_DATA", "NO_DATA",
                }
                else "لا توجد فرصة مكتملة"
            )
            report.extend([
                "",
                f"━━ {label} ━━",
                f"الاتجاه: {direction}",
                f"قوة التحليل: {item.score}/100 ({_QUALITY_AR.get(item.quality, item.quality)})",
                f"الحالة: {status}",
            ])
            if item.evidence:
                report.append("الأدلة:")
                report.extend(f"• {_translate_line(note)}" for note in item.evidence[:5])
            if item.plan:
                plan = confirmed_levels or item.plan
                entry_text = (
                    f"{plan['entry']:g} (السعر اللحظي)"
                    if confirmed_levels
                    else f"غير جاهز — منطقة الانتظار {plan['entry_low']:g} – {plan['entry_high']:g}"
                )
                report.extend([
                    "قرار الدخول:",
                    f"اكتمال شروط الدخول: {_entry_readiness_score(item, timeframe)}/100",
                    f"حالة الدخول: {_entry_readiness(item, timeframe)}",
                    f"سعر الدخول: {entry_text}",
                    f"وقف الخسارة: {plan['stop_loss']:g}",
                    f"الهدف: {plan['take_profit']:g}",
                    f"العائد إلى المخاطرة: {plan['risk_reward']}:1",
                    (
                        "شروط الدخول: تأكدت شمعة الإغلاق وإعادة الاختبار؛ "
                        "السعر الحالي داخل المنطقة."
                        if confirmed_levels
                        else f"شروط الدخول غير مكتملة: {_translate_line(plan['entry_condition'])}"
                    ),
                    f"إبطال السيناريو: {_translate_line(plan['invalidation'])}",
                ])
            else:
                report.extend([
                    "قرار الدخول:",
                    "حالة الدخول: لا دخول حالياً — لا توجد خطة مستوفية للشروط.",
                    "سعر الدخول: غير متاح",
                    "وقف الخسارة: غير متاح",
                    "الهدف: غير متاح",
                ])
            report.append(_historical_rate_text(timeframe))
            if item.cautions:
                report.append("ملاحظات: " + "؛ ".join(
                    _translate_line(note) for note in item.cautions[:2]
                ))
    else:
        evidence = "\n".join(
            f"• {_translate_line(item)}" for item in result.evidence
        ) or "• لا توجد أدلة مؤكدة"
        cautions = "\n".join(
            f"• {_translate_line(item)}" for item in result.cautions
        ) or "• لا توجد"
        report.extend([
            f"الاتجاه: {_DIRECTION_AR.get(result.direction, result.direction)}",
            f"قوة الإشارة: {result.score}/100 ({_QUALITY_AR.get(result.quality, result.quality)})",
            f"الحالة: {_STATUS_AR.get(result.status, result.status)}",
            "",
            f"الأدلة الفنية:\n{evidence}",
            "",
            f"ملاحظات ومخاطر:\n{cautions}",
            _historical_rate_text(),
        ])
    if news_items:
        headlines = "\n".join(
            f"• {item.title} ({item.source})" for item in news_items[:3]
        )
        report.append(
            "أخبار موثقة خلال آخر 60 دقيقة (العناوين بلغتها الأصلية):\n" + headlines
        )
    else:
        report.append("الأخبار خلال آخر 60 دقيقة: لا توجد عناوين مطابقة وموثقة")
    report.append(
        "Holm للقراءة والتحليل فقط؛ لا ينفذ صفقات أو أوامر ولا يضمن النتائج."
    )
    return "\n".join(report)

def _copy_keyboard(
    result, timeframes: tuple[str, ...] | None = None
) -> InlineKeyboardMarkup | None:
    """Build copy buttons only for the timeframe section being sent."""
    frames = getattr(result, "timeframe_analyses", {})
    if not frames:
        return None
    selected = set(timeframes) if timeframes is not None else set(frames)
    asset_name, symbol, _market_name = _market_identity(result)
    asset_text = f"{asset_name} ({symbol})"
    rows = []
    for timeframe in ("15m", "1h", "4h", "1d"):
        if timeframe not in selected:
            continue
        item = frames.get(timeframe)
        if item is None:
            continue
        label = {"15m": "15د", "1h": "1س", "4h": "4س", "1d": "يومي"}[timeframe]
        levels = _confirmed_trade_levels(item, timeframe)
        entry = f"{levels['entry']:g}" if levels else "لا يوجد دخول مؤكد"
        stop = f"{levels['stop_loss']:g}" if levels else "غير متاح"
        target = f"{levels['take_profit']:g}" if levels else "غير متاح"
        rows.append([
            InlineKeyboardButton(
                f"{label} الأصل", copy_text=CopyTextButton(text=asset_text)
            ),
            InlineKeyboardButton(
                f"{label} الدخول",
                copy_text=CopyTextButton(text=f"{symbol} | {label} | {entry}"),
            ),
            InlineKeyboardButton(
                f"{label} SL",
                copy_text=CopyTextButton(text=f"{symbol} | {label} | SL {stop}"),
            ),
            InlineKeyboardButton(
                f"{label} TP",
                copy_text=CopyTextButton(text=f"{symbol} | {label} | TP {target}"),
            ),
        ])
    return InlineKeyboardMarkup(rows) if rows else None


def _news_for_result(app: Application, result) -> list[NewsItem]:
    items: list[NewsItem] = app.bot_data.get("news_items", [])
    category = "crypto"
    # Revalidate at report time: cached news may have aged past the one-hour limit.
    return [
        item for item in fresh_news(items)
        if item.category == category
    ]


async def _send_result(
    bot, chat_id: int, result, news_items: list[NewsItem] | None = None,
    record_timeframes: set[str] | None = None,
) -> None:
    report = _render(result, news_items)
    # Telegram has no idempotency key. Checkpoint each acknowledged message so
    # retries resume at the next part; an accepted message with a lost ACK can
    # still be duplicated (the unavoidable at-least-once ambiguity).
    checkpoint_enabled = record_timeframes is not None
    progress_key = f"{chat_id}:{hashlib.sha256(report.encode('utf-8')).hexdigest()}"
    progress = get_state("alert_delivery_progress", {}) if checkpoint_enabled else {}
    next_part = int(progress.get(progress_key, 0)) if isinstance(progress, dict) else 0
    part_index = 0

    async def send_message(**kwargs):
        nonlocal part_index, next_part, progress
        current = part_index
        part_index += 1
        if checkpoint_enabled and current < next_part:
            return
        await bot.send_message(**kwargs)
        if checkpoint_enabled:
            if not isinstance(progress, dict):
                progress = {}
            progress[progress_key] = current + 1
            next_part = current + 1
            set_state("alert_delivery_progress", progress)
    frames = getattr(result, "timeframe_analyses", {}) or {}
    _, symbol, _ = _market_identity(result)
    market = "futures"
    timeframe_order = ("15m", "1h", "4h", "1d")
    headings = {
        timeframe: f"━━ {_TIMEFRAME_AR[timeframe]} ━━"
        for timeframe in timeframe_order
    }
    all_heading_positions = [
        (report.find(heading), timeframe)
        for timeframe, heading in headings.items()
        if report.find(heading) >= 0
    ]
    if all_heading_positions:
        all_heading_positions.sort()
        # Proactive notifications must contain only the timeframe(s) whose
        # setup fingerprint changed. Manual /analyze reports remain complete.
        heading_positions = (
            all_heading_positions
            if record_timeframes is None
            else [
                (position, timeframe)
                for position, timeframe in all_heading_positions
                if timeframe in record_timeframes
                and _confirmed_trade_levels(frames[timeframe], timeframe) is not None
            ]
        )
        if record_timeframes is not None:
            heading_positions.sort(
                key=lambda pair: (
                    -_entry_readiness_score(frames[pair[1]], pair[1]),
                    pair[0],
                )
            )
        first_position = all_heading_positions[0][0]
        header = report[:first_position].strip()
        if header:
            await send_message(chat_id=chat_id, text=header)

        footer_markers = (
            "أخبار موثقة خلال آخر 60 دقيقة",
            "الأخبار خلال آخر 60 دقيقة:",
            "Holm للقراءة والتحليل فقط",
        )
        footer_positions = [
            report.find(marker, first_position)
            for marker in footer_markers
            if report.find(marker, first_position) >= 0
        ]
        footer_start = min(footer_positions) if footer_positions else len(report)

        for position, timeframe in heading_positions:
            next_heading = next(
                (
                    heading_position
                    for heading_position, _ in all_heading_positions
                    if heading_position > position
                ),
                len(report),
            )
            end = min(next_heading, footer_start)
            section = report[position:end].strip()
            keyboard = _copy_keyboard(result, (timeframe,))
            while len(section) > 3900:
                split_at = section.rfind("\n", 0, 3900)
                if split_at < 1000:
                    split_at = 3900
                await send_message(chat_id=chat_id, text=section[:split_at])
                section = section[split_at:].lstrip()
            await send_message(
                chat_id=chat_id, text=section, reply_markup=keyboard
            )

        footer = report[footer_start:].strip()
        if footer:
            while len(footer) > 3900:
                split_at = footer.rfind("\n", 0, 3900)
                if split_at < 1000:
                    split_at = 3900
                await send_message(chat_id=chat_id, text=footer[:split_at])
                footer = footer[split_at:].lstrip()
            await send_message(chat_id=chat_id, text=footer)
    else:
        while len(report) > 3900:
            split_at = report.rfind("\n", 0, 3900)
            if split_at < 1000:
                split_at = 3900
            await send_message(chat_id=chat_id, text=report[:split_at])
            report = report[split_at:].lstrip()
        await send_message(chat_id=chat_id, text=report)
    # Remove the checkpoint only after every text part has been acknowledged.
    if checkpoint_enabled:
        progress.pop(progress_key, None)
        set_state("alert_delivery_progress", progress)
    # Persist only after Telegram confirms delivery of the complete report.
    sent_at_ms = int(time.time() * 1000)
    for timeframe, item in frames.items():
        confirmed_levels = (
            _confirmed_trade_levels(item, timeframe)
            if timeframe in _TIMEFRAME_SECONDS else None
        )
        if (
            confirmed_levels
            and (record_timeframes is None or timeframe in record_timeframes)
        ):
            try:
                record_report(
                    chat_id=chat_id, symbol=symbol, market=market,
                    timeframe=timeframe, direction=item.direction,
                    plan=confirmed_levels, sent_at_ms=sent_at_ms,
                )
            except Exception:
                log.exception("Could not persist reported setup %s %s", symbol, timeframe)
    try:
        chart_analysis = result
        chart_timeframe = "1h"
        if record_timeframes is not None:
            chart_candidates = [
                timeframe for timeframe in record_timeframes
                if timeframe in frames and getattr(frames[timeframe], "chart_data", None)
            ]
            if chart_candidates:
                chart_timeframe = max(
                    chart_candidates,
                    key=lambda timeframe: _entry_readiness_score(
                        frames[timeframe], timeframe
                    ),
                )
                chart_analysis = frames[chart_timeframe]
        chart = render_chart(chart_analysis)
        if chart is not None:
            await bot.send_photo(
                chat_id=chat_id, photo=chart,
                caption=(
                    f"{result.symbol} — مخطط بنية السعر على فريم "
                    f"{_TIMEFRAME_AR.get(chart_timeframe, chart_timeframe)}"
                )
            )
    except Exception:
        log.exception("Chart rendering or delivery failed for %s", result.symbol)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    await update.effective_message.reply_text(
        "Holm يعمل في وضع القراءة فقط على Binance USD-M Futures. الأوامر: "
        "/status، /engines، /waiting، /analyze BTCUSDT. كل فريم يُحلّل بشكل مستقل؛ "
        "قد تظهر فرص شراء وبيع متعاكسة بين الفريمات. "
        "لا يمكن تنفيذ أوامر تداول أو سحب أو تحويل."
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    app = context.application
    state = safety_status()
    news_state = "مُعدّ" if app.bot_data["news_client"] else "غير مُعدّ"
    await update.effective_message.reply_text(
        "حالة Holm: قراءة فقط (READ_ONLY)\n"
        f"تنفيذ الصفقات: {'مفعّل' if state['order_execution'] else 'معطّل'}\n"
        f"السحب: {'مفعّل' if state['withdrawals'] else 'معطّل'}\n"
        f"التحويلات: {'مفعّلة' if state['transfers'] else 'معطّلة'}\n"
        "Binance: بيانات USD-M Futures العامة فقط\n"
        f"مصدر أخبار العملات الرقمية: {news_state}\n"
        "كل فريم مستقل: 15 دقيقة، ساعة، 4 ساعات، يومي\n"
        "مراقبة تلقائية: مسح دوّار لعقود Binance USD-M Futures الدائمة فقط\n"
        f"عدد أسواق العملات المكتشفة: {app.bot_data.get('crypto_universe_size', 'جارٍ الاكتشاف')}\n"
        f"الفرص قيد الانتظار وإعادة الفحص: {len(app.bot_data.get('waiting_setups', {}))}\n"
        f"دفعة المسح: {settings.crypto_symbols_per_cycle} عملة | "
        f"حد الأسواق: {settings.max_futures_symbols}\n"
        f"محركات المسح المتزامنة: {settings.scan_worker_count} | "
        f"ميزانية تحليل العملة: {settings.analysis_timeout_seconds} ثانية\n"
        f"آخر خطأ في المسح: {app.bot_data.get('last_scan_error') or 'لا يوجد'}\n"
    )


async def engines(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    registry: EngineRegistry = context.application.bot_data["engine_registry"]
    status_ar = {
        "idle": "بانتظار التشغيل", "running": "يعمل", "healthy": "سليم",
        "degraded": "يحتاج فحصاً",
    }
    lines = ["حالة محركات Holm الستة عشر:", "READ_ONLY — مراقبة وتحليل فقط"]
    for item in registry.snapshot():
        average = item["average_duration_seconds"]
        average_text = f"{average:.2f}s" if average is not None else "—"
        lines.append(
            f"{item['name']}: {status_ar.get(item['status'], item['status'])} | "
            f"نشط {item['active']} | متوسط {average_text} | "
            f"عمليات {item['runs']} | نجاح {item['successes']} | "
            f"أخطاء {item['failures']} | عولج {item['items_processed']} | "
            f"فُحص {item['items_checked']} | اجتاز {item['items_qualified']}"
        )
        if item["name"] == "trend_validator":
            lines.append(
                f"  اتجاهات مؤكدة: {item['items_directional']} | "
                f"بلغت عتبة 75: {item['items_score_qualified']}"
            )
        elif item["name"] in {"ict_validator", "risk_validator"}:
            stage_label = (
                "خطط دخول بفجوة FVG"
                if item["name"] == "ict_validator"
                else "خطط دخلت فحص المخاطر"
            )
            lines.append(
                f"  {stage_label}: {item['items_with_plan']} | "
                f"فُحصت فعلياً: {item['items_checked']} | "
                f"اجتازت المرحلة: {item['items_qualified']}"
            )
        if item["rejection_reasons"]:
            reason_ar = {
                "non_directional": "اتجاه_غير_واضح",
                "below_signal_threshold": "أقل_من_عتبة_75",
                "invalid_direction": "اتجاه_غير_صالح",
                "insufficient_candles": "شموع_غير_كافية",
                "non_positive_atr": "ATR_غير_صالح",
                "no_unfilled_directional_fvg": "لا_FVG_غير_مملوء_متوافق",
                "no_fvg_within_2atr": "FVG_بعيد_عن_السعر",
                "invalid_stop_geometry": "وقف_خسارة_غير_صالح",
                "risk_reward_below_1_5": "RR_أقل_من_1.5",
                "plan_reason_unavailable": "سبب_الخطة_غير_متاح",
                "no_trade_plan": "لا_خطة",
                "missing_fvg_or_entry_fields": "بيانات_FVG_ناقصة",
                "invalid_fvg_or_entry_geometry": "هندسة_FVG_غير_صالحة",
                "entry_zone_differs_from_fvg": "اختلاف_الدخول_FVG",
                "non_finite_fvg_or_entry_values": "قيم_FVG_غير_محدودة",
                "missing_risk_fields": "بيانات_مخاطر_ناقصة",
                "non_finite_risk_values": "قيم_مخاطر_غير_محدودة",
                "invalid_stop_target_geometry": "هندسة_SL_TP_غير_صالحة",
                "non_positive_risk_or_reward": "مخاطرة_أو_عائد_غير_صالح",
            }
            reasons = "، ".join(
                f"{reason_ar.get(key, key)}:{value}"
                for key, value in sorted(item["rejection_reasons"].items())
            )
            lines.append(f"  أسباب عدم الاجتياز: {reasons}")
    message = "\n".join(lines)
    while len(message) > 3900:
        split_at = message.rfind("\n", 0, 3900)
        if split_at < 1000:
            split_at = 3900
        await update.effective_message.reply_text(message[:split_at])
        message = message[split_at:].lstrip()
    if message:
        await update.effective_message.reply_text(message)


async def analyze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    if not context.args:
        await update.effective_message.reply_text(
            "طريقة الاستخدام: /analyze BTCUSDT — Binance USD-M Futures فقط."
        )
        return
    symbol = context.args[0].upper().replace("/", "")
    if not symbol.isalnum() or len(symbol) > 20:
        await update.effective_message.reply_text("الرمز غير صالح.")
        return
    try:
        if len(context.args) > 1 and context.args[1].lower() != "futures":
            await update.effective_message.reply_text(
                "صيغة الأمر غير صحيحة. استخدم /analyze BTCUSDT أو /analyze BTCUSDT futures."
            )
            return
        client: BinancePublicClient = context.application.bot_data["market_client"]
        universe = await client.tradable_universe()
        if ("futures", symbol) not in universe:
            await update.effective_message.reply_text(
                "هذا الرمز غير مدرج حالياً ضمن عقود Binance USD-M Futures الدائمة "
                "المسموح بها في Holm."
            )
            return
        result = await analyze_crypto(client, symbol, settings.min_signal_score, settings)
    except Exception:
        log.exception("On-demand analysis failed for %s", symbol)
        await update.effective_message.reply_text(
            "بيانات السوق غير متاحة مؤقتاً؛ لم يتم إصدار أي إشارة."
        )
        return
    await _send_result(
        context.bot, update.effective_chat.id, result, _news_for_result(context.application, result)
    )


async def _send_changed_opportunities(
    app: Application, results: list, active_key: str
) -> None:
    """Prioritize changed setups and checkpoint delivery independently per chat."""
    settings: Settings = app.bot_data["settings"]
    state_key = f"{active_key}_by_chat"
    if state_key not in app.bot_data:
        legacy_active = app.bot_data.get(active_key, {})
        app.bot_data[state_key] = {
            str(chat_id): dict(legacy_active)
            for chat_id in settings.allowed_chat_ids
        }
    active_by_chat: dict[str, dict[str, str]] = app.bot_data[state_key]
    legacy_active: dict[str, str] = app.bot_data.setdefault(active_key, {})
    prepared: list[
        tuple[tuple[int, int], object, dict[int, tuple[set[str], dict[str, str]]]]
    ] = []

    # A notification is pending for a recipient only when that recipient has
    # not confirmed the same fingerprint. This prevents one failed chat from
    # causing duplicate delivery to chats that already succeeded.
    for result in results:
        frames = result.timeframe_analyses or {}
        per_chat: dict[int, tuple[set[str], dict[str, str]]] = {}
        changed_priorities: list[tuple[int, int]] = []
        transient_quality = {
            "INSUFFICIENT_DATA", "STALE_DATA", "FUTURE_DATA",
            "DATA_ERROR", "INVALID_DATA", "NO_DATA",
        }
        minimum_signal_score = int(getattr(settings, "min_signal_score", 75))
        for timeframe in ("15m", "1h", "4h", "1d"):
            frame = frames.get(timeframe)
            key = f"{result.symbol}:{timeframe}"
            if frame is None or frame.quality in transient_quality:
                continue
            if (
                frame.status != "ALERT_CANDIDATE"
                or not frame.plan or frame.score < minimum_signal_score
            ):
                for chat_state in active_by_chat.values():
                    chat_state.pop(key, None)
                legacy_active.pop(key, None)
                continue
            readiness = _entry_readiness_score(frame, timeframe)
            confirmed_levels = _confirmed_trade_levels(frame, timeframe)
            if not confirmed_levels:
                # Pending FVG/retest setups are deliberately not queued or notified.
                for chat_state in active_by_chat.values():
                    chat_state.pop(key, None)
                legacy_active.pop(key, None)
                continue
            plan = frame.plan
            fingerprint = "|".join(str(plan.get(field, "")) for field in (
                "entry_low", "entry_high", "stop_loss", "take_profit",
            ))
            fingerprint = f"{frame.direction}|{fingerprint}|READY"
            for chat_id in settings.allowed_chat_ids:
                chat_state = active_by_chat.setdefault(str(chat_id), {})
                if chat_state.get(key) != fingerprint:
                    timeframes, fingerprints = per_chat.setdefault(
                        chat_id, (set(), {})
                    )
                    timeframes.add(timeframe)
                    fingerprints[key] = fingerprint
                    changed_priorities.append((readiness, frame.score))
        if per_chat:
            prepared.append((max(changed_priorities, default=(0, 0)), result, per_chat))

    prepared.sort(key=lambda item: item[0], reverse=True)
    # Persist removals caused by invalidated/vanished setups even when there
    # are no new alerts to send (or a later Telegram delivery fails).
    set_state(state_key, active_by_chat)
    set_state(active_key, legacy_active)
    for _, result, per_chat in prepared:
        news = _news_for_result(app, result)
        for chat_id in settings.allowed_chat_ids:
            delivery = per_chat.get(chat_id)
            if delivery is None:
                continue
            changed_timeframes, pending_fingerprints = delivery
            await _send_result(
                app.bot, chat_id, result, news,
                record_timeframes=changed_timeframes,
            )
            # Persist immediately after each recipient's complete report succeeds.
            active_by_chat[str(chat_id)].update(pending_fingerprints)
            # Keep the legacy in-memory view accurate only when every currently
            # allowlisted recipient has confirmed this exact fingerprint.
            for key, fingerprint in pending_fingerprints.items():
                if all(
                    active_by_chat.get(str(recipient), {}).get(key) == fingerprint
                    for recipient in settings.allowed_chat_ids
                ):
                    legacy_active[key] = fingerprint
            set_state(state_key, active_by_chat)
            set_state(active_key, legacy_active)

    app.bot_data["pending_symbols"] = set()
    set_state("pending_symbols", [])



_WAITING_SETUP_LIMIT = 30
_WAITING_SETUP_MIN_READINESS = 40


def _refresh_waiting_setups(
    results: list, existing: dict[str, dict], min_signal_score: int,
    now_ms: int,
) -> dict[str, dict]:
    """Keep near-complete Futures setups under review until confirmed or invalidated."""
    waiting = {
        str(key): dict(value)
        for key, value in existing.items()
        if isinstance(value, dict)
    }
    for result in results:
        frames = getattr(result, "timeframe_analyses", {}) or {}
        symbol = str(result.symbol)
        for timeframe in ("15m", "1h", "4h", "1d"):
            key = f"{symbol}:{timeframe}"
            frame = frames.get(timeframe)
            if frame is None:
                continue
            if frame.quality in {
                "INSUFFICIENT_DATA", "STALE_DATA", "FUTURE_DATA",
                "DATA_ERROR", "INVALID_DATA", "NO_DATA",
            }:
                if key in waiting:
                    waiting[key]["last_checked_at_ms"] = now_ms
                continue
            if (
                frame.status != "ALERT_CANDIDATE"
                or not frame.plan
                or frame.score < min_signal_score
            ):
                waiting.pop(key, None)
                continue
            readiness = _entry_readiness_score(frame, timeframe, now_ms)
            if _confirmed_trade_levels(frame, timeframe, now_ms) is not None:
                waiting.pop(key, None)
                continue
            if readiness < _WAITING_SETUP_MIN_READINESS and key not in waiting:
                continue
            previous = waiting.get(key, {})
            waiting[key] = {
                "symbol": symbol.split()[0],
                "timeframe": timeframe,
                "direction": str(frame.direction),
                "score": int(frame.score),
                "readiness": readiness,
                "missing_condition": _entry_readiness(frame, timeframe, now_ms),
                "created_at_ms": int(previous.get("created_at_ms", now_ms)),
                "last_checked_at_ms": now_ms,
            }
    ranked = sorted(
        waiting.items(),
        key=lambda item: (
            int(item[1].get("readiness", 0)),
            int(item[1].get("last_checked_at_ms", 0)),
        ),
        reverse=True,
    )
    return dict(ranked[:_WAITING_SETUP_LIMIT])


async def waiting(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show near-complete setups that are being rechecked on every scan."""
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    entries = context.application.bot_data.get("waiting_setups", {})
    if not entries:
        await update.effective_message.reply_text(
            "قائمة الانتظار فارغة حالياً. ستُضاف إليها الفرص القريبة من اكتمال الشروط "
            "ويُعاد فحصها مع كل مسح تلقائي."
        )
        return
    ordered = sorted(
        entries.values(),
        key=lambda item: (int(item.get("readiness", 0)), int(item.get("score", 0))),
        reverse=True,
    )
    lines = [
        f"فرص Binance USD-M Futures قيد الانتظار: {len(ordered)}",
        "هذه ليست إشارات دخول؛ لن تُرسل كصفقات إلا بعد اكتمال الشروط.",
    ]
    for item in ordered:
        lines.extend([
            "",
            f"• {item['symbol']} — {_TIMEFRAME_AR[item['timeframe']]} — "
            f"{_DIRECTION_AR.get(item['direction'], item['direction'])}",
            f"اكتمال شروط الدخول: {item['readiness']}/100 | قوة التحليل: {item['score']}/100",
            f"الشرط المتبقي: {item['missing_condition']}",
        ])
    message = "\n".join(lines)
    while len(message) > 3900:
        split_at = message.rfind("\n", 0, 3900)
        if split_at < 1000:
            split_at = 3900
        await update.effective_message.reply_text(message[:split_at])
        message = message[split_at:].lstrip()
    if message:
        await update.effective_message.reply_text(message)


async def scheduled_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    settings: Settings = app.bot_data["settings"]
    client: BinancePublicClient = app.bot_data["market_client"]
    lock: asyncio.Lock = app.bot_data["scan_lock"]
    if lock.locked():
        log.warning("Autonomous scan skipped because the previous scan is still active")
        return

    async with lock:
        registry: EngineRegistry = app.bot_data["engine_registry"]
        coordinator_started = registry.start("coordinator")
        try:
            results, cursor, universe = await scan_market_universe_batch(
                client, settings, app.bot_data["crypto_scan_cursor"],
                settings.crypto_symbols_per_cycle, engine_registry=registry,
            )
            if not universe:
                raise RuntimeError("EmptyTradableUniverse")
            waiting_started = registry.start("waiting_rechecker")
            try:
                # Re-analyze queued symbols every cycle, independent of the rotating cursor.
                queued = app.bot_data.setdefault("waiting_setups", {})
                queued_symbols = sorted({
                    str(item.get("symbol"))
                    for item in queued.values()
                    if isinstance(item, dict) and item.get("symbol")
                })
                scanned_symbols = {str(item.symbol).split()[0] for item in results}
                waiting_semaphore = asyncio.Semaphore(
                    max(1, int(settings.scan_worker_count))
                )

                async def recheck_waiting_symbol(symbol: str):
                    if symbol in scanned_symbols:
                        return None
                    try:
                        async with waiting_semaphore:
                            async with asyncio.timeout(settings.analysis_timeout_seconds):
                                return await analyze_crypto(
                                    client, symbol, settings.min_signal_score, settings
                                )
                    except Exception:
                        log.exception("Waiting setup recheck failed for %s", symbol)
                        return None

                rechecked = await asyncio.gather(*(
                    recheck_waiting_symbol(symbol) for symbol in queued_symbols
                ))
                for result in rechecked:
                    if result is not None:
                        results.append(result)
                        scanned_symbols.add(str(result.symbol).split()[0])
                if universe and not results:
                    raise RuntimeError("NoMarketAnalysesCompleted")
                app.bot_data["waiting_setups"] = _refresh_waiting_setups(
                    results, queued, settings.min_signal_score, int(time.time() * 1000)
                )
                set_state("waiting_setups", app.bot_data["waiting_setups"])
                registry.success(
                    "waiting_rechecker", waiting_started,
                    items=len(app.bot_data["waiting_setups"]),
                )
            except Exception as exc:
                registry.failure("waiting_rechecker", waiting_started, exc)
                raise

            record_analysis_validators(registry, results)
            app.bot_data["crypto_scan_cursor"] = cursor
            set_state("crypto_scan_cursor", cursor)
            app.bot_data["crypto_universe_size"] = len(universe)
            known: set[tuple[str, str]] | None = app.bot_data["known_market_symbols"]
            if known is None:
                app.bot_data["known_market_symbols"] = set(universe)
                set_state("known_market_symbols", [list(item) for item in universe])
            else:
                # Universe changes are internal metadata, not user-facing trade alerts.
                known.update(universe)
                set_state("known_market_symbols", [list(item) for item in sorted(known)])

            quality_started = registry.start("quality_monitor")
            try:
                await _send_changed_opportunities(app, results, "active_alerts")
                registry.success("quality_monitor", quality_started, items=len(results))
            except Exception as exc:
                registry.failure("quality_monitor", quality_started, exc)
                raise

            registry.success("coordinator", coordinator_started, items=len(results))
            app.bot_data["last_scan_error"] = None
        except Exception as exc:
            registry.failure("coordinator", coordinator_started, exc)
            app.bot_data["last_scan_error"] = type(exc).__name__
            log.exception("Autonomous full-universe crypto scan failed")


async def scheduled_health_check(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Recover a stale scan safely; never overlap a running scan or patch source code."""
    app = context.application
    settings: Settings = app.bot_data["settings"]
    supervisor: SelfHealingEngine = app.bot_data["self_healing_engine"]
    result = await supervisor.recover_stale_scan(
        app.bot_data["scan_lock"],
        lambda: scheduled_scan(context),
        stale_after_seconds=max(settings.scan_interval_seconds * 3, 180),
    )
    if result in {"failed", "exhausted"}:
        log.error("Holm self-healing status: %s", result)


async def _send_once_per_recipient(
    app: Application, state_key: str, legacy_key: str,
    event_key: str, message: str,
) -> None:
    """Deliver one event once per chat, persisting each acknowledged delivery."""
    settings: Settings = app.bot_data["settings"]
    legacy_sent = app.bot_data.setdefault(legacy_key, set())
    per_chat = get_state(state_key)
    if not isinstance(per_chat, dict):
        per_chat = {
            str(chat_id): sorted(legacy_sent)
            for chat_id in settings.allowed_chat_ids
        }
    for chat_id in sorted(settings.allowed_chat_ids):
        chat_key = str(chat_id)
        sent = per_chat.setdefault(chat_key, sorted(legacy_sent))
        if event_key in sent:
            continue
        await app.bot.send_message(chat_id=chat_id, text=message)
        sent.append(event_key)
        # Persist immediately after Telegram acknowledges this recipient.
        set_state(state_key, per_chat)
    if all(
        event_key in per_chat.get(str(chat_id), [])
        for chat_id in settings.allowed_chat_ids
    ):
        legacy_sent.add(event_key)
        app.bot_data[legacy_key] = legacy_sent
        set_state(legacy_key, sorted(legacy_sent))


async def scheduled_listing_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    client: BinancePublicClient = app.bot_data["market_client"]
    try:
        announcements = await client.upcoming_crypto_listings()
        known: set[str] = app.bot_data["known_listing_urls"]
        if not known:
            # Seed with recent official notices once, without replaying the whole archive.
            new_items = announcements[:5]
        else:
            new_items = [
                item for item in announcements if item["url"] not in known
            ]
        for item in new_items:
            message = (
                "إعلان إدراج عملة من Binance:\n"
                f"{item['title']}\n"
                f"{item['url']}\n"
                "تحقق من موعد الإدراج والتفاصيل من الإعلان الرسمي؛ "
                "لا تُعامل الخبر وحده كإشارة تداول."
            )
            await _send_once_per_recipient(
                app, "known_listing_urls_by_chat", "known_listing_urls",
                item["url"], message,
            )
            known.add(item["url"])
        known.update(item["url"] for item in announcements)
        set_state("known_listing_urls", sorted(known))
    except Exception:
        log.exception("Binance official listing-announcement scan failed")


async def scheduled_news_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Refresh fresh news for trade-context enrichment; never send standalone news pings."""
    app = context.application
    client: FinnhubNewsClient | None = app.bot_data["news_client"]
    if client is None:
        return
    try:
        app.bot_data["news_items"] = await client.latest()
    except Exception:
        log.exception("Finnhub news refresh failed")


async def scheduled_performance_review(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    now_ms = int(time.time() * 1000)
    try:
        reports = [row for row in due_reports(now_ms) if row["market"] == "futures"]
    except Exception:
        log.exception("Could not load due Holm performance reports")
        return
    if not reports:
        return
    outcomes = []
    for report in reports:
        try:
            timeframe = report["timeframe"]
            if report["market"] != "futures":
                continue
            client: BinancePublicClient = app.bot_data["market_client"]
            rows = await client.futures_klines(report["symbol"], timeframe, limit=500)
            candles = client.normalize_klines(rows)
            outcome, detail = evaluate_setup(candles, report, now_ms)
            if outcome != "PENDING":
                outcomes.append({**report, "outcome": outcome, "detail": detail})
        except Exception:
            log.exception("Performance review failed for report id=%s", report["id"])
            # Leave unprocessed rows pending; never mark a data/API failure as a loss.
    if not outcomes:
        return
    for chat_id in sorted({int(item["chat_id"]) for item in outcomes}):
        own = [item for item in outcomes if int(item["chat_id"]) == chat_id]
        lines = [
            "تقرير Holm الدوري — مراجعة التقارير التي مرّ عليها 24 ساعة",
            f"عدد التقارير/الفريمات التي تمت مراجعتها: {len(own)}",
        ]
        for timeframe in ("15m", "1h", "4h", "1d"):
            group = [item for item in own if item["timeframe"] == timeframe]
            if not group:
                continue
            wins = sum(item["outcome"] == "WIN" for item in group)
            losses = sum(item["outcome"] == "LOSS" for item in group)
            label = _TIMEFRAME_AR[timeframe]
            lines.extend([
                "",
                f"━━ {label} ━━",
                f"النجاحات: {wins} | الخسائر: {losses}",
                f"حالات غير محسومة أو لم تصل للدخول: {len(group) - wins - losses}",
            ])
            for item in group:
                status_ar = {
                    "WIN": "نجحت", "LOSS": "خسرت", "AMBIGUOUS": "غير محسومة (ترتيب الشمعة مجهول)",
                    "NO_ENTRY": "لم يصل السعر للدخول",
                    "NO_EXIT": "لم يصل لهدف أو وقف خلال فترة القياس",
                }[item["outcome"]]
                lines.append(f"• {item['symbol']}: {status_ar}")
        wins = sum(item["outcome"] == "WIN" for item in own)
        losses = sum(item["outcome"] == "LOSS" for item in own)
        unresolved = len(own) - wins - losses
        lines.extend([
            "",
            f"الإجمالي — نجاح: {wins} | خسارة: {losses}",
            f"غير محسوم/لم يصل للدخول: {unresolved}",
            "لا تُحتسب الحالات غير المحسومة أو التي لم تصل لمنطقة الدخول ضمن النجاح أو الخسارة.",
            "هذا تقييم تاريخي للخطط المرسلة وليس ضماناً للنتائج أو تنفيذاً للصفقات.",
        ])
        try:
            await app.bot.send_message(chat_id=chat_id, text="\n".join(lines))
        except Exception:
            # Keep these rows pending so a later hourly retry can deliver the review.
            log.exception("Could not deliver Holm performance summary to chat %s", chat_id)
            continue
        for item in own:
            try:
                finish_report(
                    item["id"], item["outcome"], item["detail"], now_ms
                )
            except Exception:
                # Delivery succeeded; an idempotent retry may duplicate the message,
                # but must never discard an outcome that was not persisted.
                log.exception(
                    "Could not persist delivered performance result id=%s", item["id"]
                )


async def _post_init(app: Application) -> None:
    settings: Settings = app.bot_data["settings"]
    app.job_queue.run_repeating(
        scheduled_scan, interval=settings.scan_interval_seconds, first=5,
        name="autonomous-full-crypto-market-watch",
    )
    # Listing announcements are intentionally not pushed: Holm alerts are trade-only.
    app.job_queue.run_repeating(
        scheduled_performance_review, interval=3600, first=60,
        name="daily-reported-setup-performance-review",
    )
    app.job_queue.run_repeating(
        scheduled_health_check, interval=settings.engine_health_interval_seconds,
        first=settings.engine_health_interval_seconds, name="holm-self-healing-health-check",
    )
    if app.bot_data["news_client"] is not None:
        app.job_queue.run_repeating(
            scheduled_news_scan, interval=settings.news_scan_interval_seconds, first=15,
            name="fresh-crypto-news"
        )


def _futures_only_persisted_state(
    markets: list[Any] | None, alerts: dict[str, Any] | None,
) -> tuple[set[tuple[str, str]] | None, dict[str, Any]]:
    """Discard legacy Spot entries when restoring the Futures-only scanner."""
    futures_markets = None
    if markets is not None:
        futures_markets = {
            (str(item[0]), str(item[1]))
            for item in markets
            if isinstance(item, (list, tuple))
            and len(item) == 2
            and str(item[0]).lower() == "futures"
        }
    futures_alerts = {
        str(key): value
        for key, value in (alerts or {}).items()
        if " Futures:" in str(key) and " Spot:" not in str(key)
    }
    return futures_markets, futures_alerts


def _restore_active_alerts_by_chat(
    saved_by_chat: Any, legacy_alerts: dict[str, Any],
    allowed_chat_ids: set[int] | list[int],
) -> dict[str, dict[str, Any]]:
    """Restore only allowlisted recipients and give new recipients an empty state."""
    if not isinstance(saved_by_chat, dict):
        return {
            str(chat_id): dict(legacy_alerts)
            for chat_id in allowed_chat_ids
        }
    active_by_chat: dict[str, dict[str, Any]] = {}
    for chat_id in allowed_chat_ids:
        chat_key = str(chat_id)
        chat_alerts = saved_by_chat.get(chat_key, {})
        if not isinstance(chat_alerts, dict):
            chat_alerts = {}
        _, filtered = _futures_only_persisted_state(None, chat_alerts)
        active_by_chat[chat_key] = filtered
    return active_by_chat


def build_application(settings: Settings) -> Application:
    # HTTPX request URLs for Telegram include the bot token; never log them at INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    if not settings.telegram_token or not settings.allowed_chat_ids:
        raise RuntimeError(
            "HOLM_TELEGRAM_TOKEN and allowlisted HOLM_TELEGRAM_CHAT_IDS are required"
        )
    app = Application.builder().token(settings.telegram_token).post_init(_post_init).build()
    app.bot_data["settings"] = settings
    app.bot_data["market_client"] = BinancePublicClient(settings.binance_futures_base_url)
    app.bot_data["engine_registry"] = EngineRegistry()
    app.bot_data["self_healing_engine"] = SelfHealingEngine(app.bot_data["engine_registry"])
    app.bot_data["scan_lock"] = asyncio.Lock()
    app.bot_data["news_client"] = (
        FinnhubNewsClient(settings.news_api_key) if settings.news_api_key else None
    )
    saved_markets = get_state("known_market_symbols")
    saved_alerts = get_state("active_alerts", {})
    saved_by_chat = get_state("active_alerts_by_chat")
    futures_markets, futures_alerts = _futures_only_persisted_state(
        saved_markets, saved_alerts,
    )
    active_by_chat = _restore_active_alerts_by_chat(
        saved_by_chat, futures_alerts, settings.allowed_chat_ids,
    )
    if active_by_chat != saved_by_chat:
        set_state("active_alerts_by_chat", active_by_chat)
    app.bot_data["active_alerts"] = futures_alerts  # legacy compatibility
    app.bot_data["active_alerts_by_chat"] = active_by_chat
    app.bot_data["pending_symbols"] = set(get_state("pending_symbols", []))
    saved_waiting = get_state("waiting_setups", {})
    app.bot_data["waiting_setups"] = saved_waiting if isinstance(saved_waiting, dict) else {}
    app.bot_data["crypto_scan_cursor"] = int(get_state("crypto_scan_cursor", 0))
    app.bot_data["crypto_universe_size"] = 0
    app.bot_data["known_market_symbols"] = futures_markets
    # Persist the migration immediately so old Spot fingerprints cannot leak
    # back into the Futures-only scanner after a later restart.
    if saved_markets is not None and futures_markets != {
        tuple(item) for item in saved_markets
        if isinstance(item, (list, tuple)) and len(item) == 2
    }:
        set_state("known_market_symbols", [list(item) for item in sorted(futures_markets)])
    if futures_alerts != (saved_alerts or {}):
        set_state("active_alerts", futures_alerts)
    app.bot_data["known_listing_urls"] = set(get_state("known_listing_urls", []))
    app.bot_data["news_items"] = []
    app.bot_data["news_sent_ids"] = set(get_state("news_sent_ids", []))
    # Remove obsolete Forex scanner cursors and alert caches from the Futures-only DB.
    for legacy_key in ("fx_scan_cursor", "known_fx_symbols", "active_fx_alerts"):
        delete_state(legacy_key)
    app.add_handler(TypeHandler(Update, _log_incoming_update), group=-1)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("waiting", waiting))
    app.add_handler(CommandHandler("engines", engines))
    app.add_handler(CommandHandler("analyze", analyze))
    return app
