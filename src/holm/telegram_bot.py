from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from holm.chart import render_chart
from holm.config import Settings
from holm.market_data import BinancePublicClient
from holm.safety import safety_status
from holm.scanner import analyze_crypto, scan_watchlist

log = logging.getLogger(__name__)


def _authorized(update: Update, settings: Settings) -> bool:
    chat = update.effective_chat
    return bool(settings.allowed_chat_ids and chat and chat.id in settings.allowed_chat_ids)


def _render(result) -> str:
    evidence = "\n".join(f"• {item}" for item in result.evidence) or "• No confirming evidence"
    cautions = "\n".join(f"• {item}" for item in result.cautions) or "• None"
    return (
        f"Holm analysis — {result.symbol}\n"
        f"Direction: {result.direction}\nScore: {result.score}/100 ({result.quality})\n"
        f"Status: {result.status}\n\nEvidence:\n{evidence}\n\nCautions:\n{cautions}\n\n"
        "This is market analysis only, not an order or guaranteed outcome."
    )


async def _send_result(bot, chat_id: int, result) -> None:
    await bot.send_message(chat_id=chat_id, text=_render(result))
    try:
        chart = render_chart(result)
        if chart is not None:
            await bot.send_photo(
                chat_id=chat_id, photo=chart,
                caption=f"{result.symbol} — hourly price structure (illustrative analysis chart)"
            )
    except Exception:
        log.exception("Chart rendering or delivery failed for %s", result.symbol)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    await update.effective_message.reply_text(
        "Holm is online in READ-ONLY mode. Commands: /status, /analyze BTCUSDT [spot|futures]. "
        "No orders, withdrawals or transfers are possible."
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    state = safety_status()
    await update.effective_message.reply_text(
        "Holm status: READ_ONLY\n"
        f"Order execution: {state['order_execution']}\n"
        f"Withdrawals: {state['withdrawals']}\n"
        f"Transfers: {state['transfers']}\n"
        "Binance: public Spot/Futures market data only\nFX/XAU: provider not configured yet"
    )


async def analyze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /analyze BTCUSDT [spot|futures]")
        return
    symbol = context.args[0].upper()
    if not symbol.isalnum() or len(symbol) > 20:
        await update.effective_message.reply_text("Invalid symbol.")
        return
    if symbol in {"XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD"}:
        await update.effective_message.reply_text(
            f"{symbol}: no read-only FX/gold provider is configured. "
            "No price or signal will be invented."
        )
        return
    market = context.args[1].lower() if len(context.args) > 1 else "spot"
    if market not in {"spot", "futures"}:
        await update.effective_message.reply_text("Market must be spot or futures.")
        return
    client: BinancePublicClient = context.application.bot_data["market_client"]
    try:
        result = await analyze_crypto(
            client, symbol, settings.min_signal_score, settings, futures=(market == "futures")
        )
    except Exception:
        log.exception("On-demand analysis failed for %s", symbol)
        await update.effective_message.reply_text(
            "Market data is temporarily unavailable; no signal issued."
        )
        return
    await _send_result(context.bot, update.effective_chat.id, result)


async def scheduled_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    settings: Settings = app.bot_data["settings"]
    client: BinancePublicClient = app.bot_data["market_client"]
    try:
        results = await scan_watchlist(client, settings)
        active: dict[str, str] = app.bot_data["active_alerts"]
        current: dict[str, str] = {}
        for result in results:
            if result.status != "ALERT_CANDIDATE":
                continue
            key = result.symbol
            current[key] = result.direction
            if active.get(key) == result.direction:
                continue
            for chat_id in settings.allowed_chat_ids:
                await _send_result(app.bot, chat_id, result)
        # Clear a symbol after its setup disappears, allowing a genuinely new setup later.
        app.bot_data["active_alerts"] = current
    except Exception:
        log.exception("Scheduled market scan failed")


async def _post_init(app: Application) -> None:
    settings: Settings = app.bot_data["settings"]
    app.job_queue.run_repeating(
        scheduled_scan, interval=settings.scan_interval_seconds, first=5, name="market-watch"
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
    app.bot_data["active_alerts"] = {}
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("analyze", analyze))
    return app
