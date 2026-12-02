from __future__ import annotations

import logging
import re

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from holm.chart import render_chart
from holm.config import Settings
from holm.fx import is_fx_symbol
from holm.fx_data import TwelveDataClient
from holm.market_data import BinancePublicClient
from holm.news import FinnhubNewsClient, NewsItem
from holm.safety import safety_status
from holm.scanner import (
    DEFAULT_FX_WATCHLIST,
    analyze_crypto,
    analyze_fx,
    scan_fx_watchlist,
    scan_watchlist,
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


def _authorized(update: Update, settings: Settings) -> bool:
    chat = update.effective_chat
    return bool(settings.allowed_chat_ids and chat and chat.id in settings.allowed_chat_ids)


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
            "Candle range expands above average (FX range proxy, not volume)",
            "مدى الشمعة أعلى من المتوسط (بديل تقريبي، وليس حجماً متداولاً)",
        ),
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
            "No material candle-range expansion; FX tick volume unavailable",
            "لا يوجد اتساع واضح في مدى الشمعة؛ حجم تداول الفوركس غير متاح",
        ),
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
    invalidation = re.match(r"^(15m|1h|4h|1d) close (below|above) (.+)$", line)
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
    report = [f"تحليل Holm متعدد الأطر — {result.symbol}"]
    timeframe_analyses = getattr(result, "timeframe_analyses", {})
    if timeframe_analyses:
        for timeframe in ("15m", "1h", "4h", "1d"):
            item = timeframe_analyses[timeframe]
            label = _TIMEFRAME_AR[timeframe]
            direction = _DIRECTION_AR.get(item.direction, item.direction)
            status = (
                "فرصة مشروطة مكتملة التحليل"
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
                plan = item.plan
                report.extend([
                    "الخطة التحليلية المشروطة (ليست أمراً):",
                    f"منطقة الدخول: {plan['entry_low']:g} – {plan['entry_high']:g}",
                    f"وقف الخسارة: {plan['stop_loss']:g}",
                    f"الهدف: {plan['take_profit']:g}",
                    f"العائد إلى المخاطرة: {plan['risk_reward']}:1",
                    f"شرط التفعيل: {_translate_line(plan['entry_condition'])}",
                    f"إبطال السيناريو: {_translate_line(plan['invalidation'])}",
                ])
            if item.cautions:
                report.append("ملاحظات: " + "؛ ".join(
                    _translate_line(note) for note in item.cautions[:2]
                ))
    else:
        evidence = "\\n".join(
            f"• {_translate_line(item)}" for item in result.evidence
        ) or "• لا توجد أدلة مؤكدة"
        cautions = "\\n".join(
            f"• {_translate_line(item)}" for item in result.cautions
        ) or "• لا توجد"
        report.extend([
            f"الاتجاه: {_DIRECTION_AR.get(result.direction, result.direction)}",
            f"قوة الإشارة: {result.score}/100 ({_QUALITY_AR.get(result.quality, result.quality)})",
            f"الحالة: {_STATUS_AR.get(result.status, result.status)}",
            "",
            f"الأدلة الفنية:\\n{evidence}",
            "",
            f"ملاحظات ومخاطر:\\n{cautions}",
        ])
    report.extend([
        "",
        "نسبة النجاح التاريخية: غير متاحة حالياً (لا توجد عينة كافية من نتائج "
        "إشارات مغلقة وموثقة).",
    ])
    if news_items:
        headlines = "\\n".join(
            f"• {item.title} ({item.source})" for item in news_items[:3]
        )
        report.append(
            "أخبار موثقة خلال آخر 60 دقيقة (العناوين بلغتها الأصلية):\\n" + headlines
        )
    else:
        report.append("الأخبار خلال آخر 60 دقيقة: لا توجد عناوين مطابقة وموثقة")
    report.append(
        "Holm للقراءة والتحليل فقط؛ لا ينفذ صفقات أو أوامر ولا يضمن النتائج."
    )
    return "\\n".join(report)

def _news_for_result(app: Application, result) -> list[NewsItem]:
    items: list[NewsItem] = app.bot_data.get("news_items", [])
    category = "forex" if "FX" in result.symbol or "XAU" in result.symbol else "crypto"
    return [item for item in items if item.category == category]


async def _send_result(bot, chat_id: int, result, news_items: list[NewsItem] | None = None) -> None:
    report = _render(result, news_items)
    while len(report) > 3900:
        split_at = report.rfind("\\n", 0, 3900)
        if split_at < 1000:
            split_at = 3900
        await bot.send_message(chat_id=chat_id, text=report[:split_at])
        report = report[split_at:].lstrip()
    await bot.send_message(chat_id=chat_id, text=report)
    try:
        chart = render_chart(result)
        if chart is not None:
            await bot.send_photo(
                chat_id=chat_id, photo=chart,
                caption=f"{result.symbol} — مخطط بنية السعر على فريم الساعة"
            )
    except Exception:
        log.exception("Chart rendering or delivery failed for %s", result.symbol)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    await update.effective_message.reply_text(
        "Holm يعمل في وضع القراءة فقط. الأوامر: /status، /analyze BTCUSDT [spot|futures]، "
        "/analyze EURUSD أو /analyze XAUUSD. كل فريم يُحلّل بشكل مستقل؛ "
        "قد تظهر فرص شراء وبيع متعاكسة بين الفريمات. "
        "لا يمكن تنفيذ أوامر تداول أو سحب أو تحويل."
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    app = context.application
    state = safety_status()
    fx_state = "مُعدّ" if app.bot_data["fx_client"] else "غير مُعدّ"
    news_state = "مُعدّ" if app.bot_data["news_client"] else "غير مُعدّ"
    await update.effective_message.reply_text(
        "حالة Holm: قراءة فقط (READ_ONLY)\n"
        f"تنفيذ الصفقات: {'مفعّل' if state['order_execution'] else 'معطّل'}\n"
        f"السحب: {'مفعّل' if state['withdrawals'] else 'معطّل'}\n"
        f"التحويلات: {'مفعّلة' if state['transfers'] else 'معطّلة'}\n"
        "Binance: بيانات السوق العامة Spot/Futures فقط\n"
        f"مزود الفوركس والذهب للقراءة فقط: {fx_state}\n"
        f"مصدر أخبار العملات والفوركس: {news_state}\n"
        "كل فريم مستقل: 15 دقيقة، ساعة، 4 ساعات، يومي"
    )


async def analyze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    if not context.args:
        await update.effective_message.reply_text(
            "طريقة الاستخدام: /analyze BTCUSDT [spot|futures] أو /analyze EURUSD أو /analyze XAUUSD"
        )
        return
    symbol = context.args[0].upper().replace("/", "")
    if not symbol.isalnum() or len(symbol) > 20:
        await update.effective_message.reply_text("الرمز غير صالح.")
        return
    try:
        if symbol in DEFAULT_FX_WATCHLIST or is_fx_symbol(symbol):
            fx_client: TwelveDataClient | None = context.application.bot_data["fx_client"]
            if fx_client is None:
                await update.effective_message.reply_text(
                    "مفتاح بيانات الفوركس والذهب غير مُعدّ. لن يتم اختلاق أسعار أو إشارات."
                )
                return
            result = await analyze_fx(fx_client, symbol, settings.min_signal_score)
        else:
            market = context.args[1].lower() if len(context.args) > 1 else "spot"
            if market not in {"spot", "futures"}:
                await update.effective_message.reply_text("السوق يجب أن يكون spot أو futures.")
                return
            client: BinancePublicClient = context.application.bot_data["market_client"]
            result = await analyze_crypto(
                client, symbol, settings.min_signal_score, settings, futures=(market == "futures")
            )
    except Exception:
        log.exception("On-demand analysis failed for %s", symbol)
        await update.effective_message.reply_text(
            "بيانات السوق غير متاحة مؤقتاً؛ لم يتم إصدار أي إشارة."
        )
        return
    await _send_result(
        context.bot, update.effective_chat.id, result, _news_for_result(context.application, result)
    )


async def scheduled_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    settings: Settings = app.bot_data["settings"]
    client: BinancePublicClient = app.bot_data["market_client"]
    try:
        results = await scan_watchlist(client, settings)
        active: dict[str, str] = app.bot_data["active_alerts"]
        current: dict[str, str] = {}
        for result in results:
            frame_results = result.timeframe_analyses or {}
            for timeframe, frame in frame_results.items():
                if frame.status != "ALERT_CANDIDATE" or frame.plan is None:
                    continue
                key = f"{result.symbol}:{timeframe}"
                current[key] = frame.direction
            changed = any(
                active.get(key) != direction for key, direction in current.items()
                if key.startswith(result.symbol + ":")
            )
            if changed:
                news = _news_for_result(app, result)
                for chat_id in settings.allowed_chat_ids:
                    await _send_result(app.bot, chat_id, result, news)
        app.bot_data["active_alerts"] = current
    except Exception:
        log.exception("Scheduled crypto scan failed")


async def scheduled_fx_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    settings: Settings = app.bot_data["settings"]
    client: TwelveDataClient | None = app.bot_data["fx_client"]
    if client is None:
        return
    try:
        results = await scan_fx_watchlist(client, settings)
        active: dict[str, str] = app.bot_data["active_fx_alerts"]
        current: dict[str, str] = {}
        for result in results:
            frame_results = result.timeframe_analyses or {}
            for timeframe, frame in frame_results.items():
                if frame.status != "ALERT_CANDIDATE" or frame.plan is None:
                    continue
                key = f"{result.symbol}:{timeframe}"
                current[key] = frame.direction
            changed = any(
                active.get(key) != direction for key, direction in current.items()
                if key.startswith(result.symbol + ":")
            )
            if changed:
                news = _news_for_result(app, result)
                for chat_id in settings.allowed_chat_ids:
                    await _send_result(app.bot, chat_id, result, news)
        app.bot_data["active_fx_alerts"] = current
    except Exception:
        log.exception("Scheduled FX/XAU scan failed")


async def scheduled_news_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    client: FinnhubNewsClient | None = app.bot_data["news_client"]
    if client is None:
        return
    try:
        items = await client.latest()
        app.bot_data["news_items"] = items
        sent_ids: set[str] = app.bot_data["news_sent_ids"]
        new_items = [item for item in items if item.item_id and item.item_id not in sent_ids]
        for item in new_items[:8]:
            text = (
                f"خبر سوق جديد — {item.category.upper()}\n"
                f"{item.title}\nالمصدر: {item.source}\n"
                f"تاريخ النشر: {item.published_at.isoformat()}\n"
                f"{item.summary[:700]}\n{item.url}"
            )
            for chat_id in app.bot_data["settings"].allowed_chat_ids:
                await app.bot.send_message(chat_id=chat_id, text=text)
            sent_ids.add(item.item_id)
        if len(sent_ids) > 1000:
            app.bot_data["news_sent_ids"] = set(list(sent_ids)[-500:])
    except Exception:
        log.exception("Finnhub news refresh failed")


async def _post_init(app: Application) -> None:
    settings: Settings = app.bot_data["settings"]
    app.job_queue.run_repeating(
        scheduled_scan, interval=settings.scan_interval_seconds, first=5, name="crypto-market-watch"
    )
    if app.bot_data["fx_client"] is not None:
        app.job_queue.run_repeating(
            scheduled_fx_scan, interval=settings.fx_scan_interval_seconds, first=30,
            name="fx-and-gold-market-watch"
        )
    if app.bot_data["news_client"] is not None:
        app.job_queue.run_repeating(
            scheduled_news_scan, interval=settings.news_scan_interval_seconds, first=15,
            name="fresh-crypto-forex-news"
        )


def build_application(settings: Settings) -> Application:
    if not settings.telegram_token or not settings.allowed_chat_ids:
        raise RuntimeError(
            "HOLM_TELEGRAM_TOKEN and allowlisted HOLM_TELEGRAM_CHAT_IDS are required"
        )
    app = Application.builder().token(settings.telegram_token).post_init(_post_init).build()
    app.bot_data["settings"] = settings
    app.bot_data["market_client"] = BinancePublicClient(
        settings.binance_base_url, settings.binance_futures_base_url
    )
    app.bot_data["fx_client"] = (
        TwelveDataClient(settings.fx_api_key) if settings.fx_api_key else None
    )
    app.bot_data["news_client"] = (
        FinnhubNewsClient(settings.news_api_key) if settings.news_api_key else None
    )
    app.bot_data["active_alerts"] = {}
    app.bot_data["active_fx_alerts"] = {}
    app.bot_data["news_items"] = []
    app.bot_data["news_sent_ids"] = set()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("analyze", analyze))
    return app
