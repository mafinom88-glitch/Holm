from __future__ import annotations

import logging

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
from holm.state import StateStore
from holm.tracking import (
    FINAL_STATES,
    evaluate_plan,
    followup_message,
    plan_key,
)

log = logging.getLogger(__name__)


def _authorized(update: Update, settings: Settings) -> bool:
    chat = update.effective_chat
    return bool(settings.allowed_chat_ids and chat and chat.id in settings.allowed_chat_ids)


def _render(result, news_items: list[NewsItem] | None = None) -> str:
    evidence = "\n".join(f"• {item}" for item in result.evidence) or "• No confirming evidence"
    cautions = "\n".join(f"• {item}" for item in result.cautions) or "• None"
    report = (
        f"Holm analysis — {result.symbol}\n"
        f"Direction: {result.direction}\nScore: {result.score}/100 ({result.quality})\n"
        f"Status: {result.status}\n\nEvidence:\n{evidence}\n\nCautions:\n{cautions}"
    )
    if result.plan:
        plan = result.plan
        report += (
            "\n\nConditional setup plan (not an order):\n"
            f"Entry zone: {plan['entry_low']:g} – {plan['entry_high']:g}\n"
            f"Stop loss: {plan['stop_loss']:g}\n"
            f"Take profit: {plan['take_profit']:g}\n"
            f"Risk/reward: {plan['risk_reward']}:1\n"
            f"Target basis: {plan['target_source']}\n"
            f"Entry condition: {plan['entry_condition']}\n"
            f"Invalidation: {plan['invalidation']}"
        )
    if news_items:
        headlines = "\n".join(
            f"• {item.title} ({item.source})" for item in news_items[:3]
        )
        report += f"\n\nFresh news (last 60 min):\n{headlines}"
    else:
        report += "\n\nFresh news (last 60 min): no verified matching headlines"
    return report + "\n\nMarket analysis only. No trading or guaranteed outcome."


def _news_for_result(app: Application, result) -> list[NewsItem]:
    items: list[NewsItem] = app.bot_data.get("news_items", [])
    category = "forex" if "FX" in result.symbol or "XAU" in result.symbol else "crypto"
    return [item for item in items if item.category == category]


async def _send_result(
    bot, chat_id: int, result, news_items: list[NewsItem] | None = None
) -> None:
    await bot.send_message(chat_id=chat_id, text=_render(result, news_items))
    try:
        chart = render_chart(result)
        if chart is not None:
            await bot.send_photo(
                chat_id=chat_id, photo=chart,
                caption=f"{result.symbol} — hourly price structure (analysis chart)"
            )
    except Exception:
        log.exception("Chart rendering or delivery failed for %s", result.symbol)


async def _send_followup(app: Application, symbol: str, status: str, price: float) -> None:
    message = followup_message(symbol, status, price)
    for chat_id in app.bot_data["settings"].allowed_chat_ids:
        await app.bot.send_message(chat_id=chat_id, text=message)


async def _process_results(
    app: Application,
    results: list,
    active_state_key: str,
    closed_state_key: str,
) -> None:
    active: dict = app.bot_data[active_state_key]
    closed: set[str] = set(app.bot_data[closed_state_key])
    for result in results:
        symbol = result.symbol
        existing = active.get(symbol)

        if result.plan and result.status == "ALERT_CANDIDATE":
            key = plan_key(symbol, result.plan)
            if key in closed:
                continue
            if existing and existing.get("key") != key:
                _, price = evaluate_plan(existing["plan"], result.chart_data)
                await _send_followup(app, symbol, "WITHDRAWN", price)
                closed.add(existing["key"])
                existing = None
                active.pop(symbol, None)

            previous_status = existing.get("status") if existing else None
            status, price = evaluate_plan(
                result.plan, result.chart_data, previous_status
            )
            if existing is None:
                if status in FINAL_STATES:
                    closed.add(key)
                    await _send_followup(app, symbol, status, price)
                    continue
                active[symbol] = {
                    "key": key,
                    "plan": result.plan,
                    "status": status,
                }
                for chat_id in app.bot_data["settings"].allowed_chat_ids:
                    await _send_result(
                        app.bot, chat_id, result, _news_for_result(app, result)
                    )
                if status != "WAITING_FOR_ENTRY":
                    await _send_followup(app, symbol, status, price)
            else:
                existing["plan"] = result.plan
                existing["status"] = status
                if status != previous_status:
                    await _send_followup(app, symbol, status, price)
                if status in FINAL_STATES:
                    active.pop(symbol, None)
                    closed.add(key)

        elif existing and result.chart_data:
            price = float(result.chart_data[-1]["close"])
            await _send_followup(app, symbol, "WITHDRAWN", price)
            active.pop(symbol, None)
            closed.add(existing["key"])

    if len(closed) > 1000:
        closed = set(list(closed)[-500:])
    app.bot_data[active_state_key] = active
    app.bot_data[closed_state_key] = list(closed)
    store: StateStore = app.bot_data["state_store"]
    store.set(active_state_key, active)
    store.set(closed_state_key, sorted(closed))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    await update.effective_message.reply_text(
        "Holm is online in READ-ONLY mode. Commands: /status, /analyze BTCUSDT [spot|futures], "
        "/analyze EURUSD or /analyze XAUUSD. No orders, withdrawals or transfers are possible."
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    app = context.application
    state = safety_status()
    fx_state = "configured" if app.bot_data["fx_client"] else "not configured"
    news_state = "configured" if app.bot_data["news_client"] else "not configured"
    active_count = (
        len(app.bot_data["active_crypto_plans"])
        + len(app.bot_data["active_fx_plans"])
    )
    await update.effective_message.reply_text(
        "Holm status: READ_ONLY\n"
        f"Order execution: {state['order_execution']}\n"
        f"Withdrawals: {state['withdrawals']}\n"
        f"Transfers: {state['transfers']}\n"
        f"Active setup tracking: {active_count}\n"
        "Binance: public Spot/Futures market data only\n"
        f"FX/XAU read-only data provider: {fx_state}\n"
        f"Crypto/FX news feed: {news_state}"
    )


async def analyze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    if not context.args:
        await update.effective_message.reply_text(
            "Usage: /analyze BTCUSDT [spot|futures] or /analyze EURUSD"
        )
        return
    symbol = context.args[0].upper().replace("/", "")
    if not symbol.isalnum() or len(symbol) > 20:
        await update.effective_message.reply_text("Invalid symbol.")
        return
    try:
        if symbol in DEFAULT_FX_WATCHLIST or is_fx_symbol(symbol):
            fx_client: TwelveDataClient | None = context.application.bot_data["fx_client"]
            if fx_client is None:
                await update.effective_message.reply_text(
                    "FX/XAU data key is not configured. No price or signal will be invented."
                )
                return
            result = await analyze_fx(fx_client, symbol, settings.min_signal_score)
        else:
            market = context.args[1].lower() if len(context.args) > 1 else "spot"
            if market not in {"spot", "futures"}:
                await update.effective_message.reply_text("Market must be spot or futures.")
                return
            client: BinancePublicClient = context.application.bot_data["market_client"]
            result = await analyze_crypto(
                client, symbol, settings.min_signal_score, settings, futures=(market == "futures")
            )
    except Exception:
        log.exception("On-demand analysis failed for %s", symbol)
        await update.effective_message.reply_text(
            "Market data is temporarily unavailable; no signal issued."
        )
        return
    await _send_result(
        context.bot, update.effective_chat.id, result,
        _news_for_result(context.application, result)
    )


async def scheduled_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    settings: Settings = app.bot_data["settings"]
    client: BinancePublicClient = app.bot_data["market_client"]
    try:
        results = await scan_watchlist(client, settings)
        await _process_results(
            app, results, "active_crypto_plans", "closed_crypto_plans"
        )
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
        await _process_results(
            app, results, "active_fx_plans", "closed_fx_plans"
        )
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
        sent_ids: set[str] = set(app.bot_data["news_sent_ids"])
        new_items = [item for item in items if item.item_id and item.item_id not in sent_ids]
        for item in new_items[:8]:
            text = (
                f"Holm fresh market news — {item.category.upper()}\n"
                f"{item.title}\nSource: {item.source}\n"
                f"Published: {item.published_at.isoformat()}\n"
                f"{item.summary[:700]}\n{item.url}"
            )
            for chat_id in app.bot_data["settings"].allowed_chat_ids:
                await app.bot.send_message(chat_id=chat_id, text=text)
            sent_ids.add(item.item_id)
        if len(sent_ids) > 1000:
            sent_ids = set(list(sent_ids)[-500:])
        app.bot_data["news_sent_ids"] = sent_ids
        store: StateStore = app.bot_data["state_store"]
        store.set("news_sent_ids", sorted(sent_ids))
    except Exception:
        log.exception("Finnhub news refresh failed")


async def _post_init(app: Application) -> None:
    settings: Settings = app.bot_data["settings"]
    app.job_queue.run_repeating(
        scheduled_scan, interval=settings.scan_interval_seconds, first=5,
        name="crypto-market-watch"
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
    store = StateStore(settings.state_db_path)
    app.bot_data["settings"] = settings
    app.bot_data["state_store"] = store
    app.bot_data["market_client"] = BinancePublicClient(
        settings.binance_base_url, settings.binance_futures_base_url
    )
    app.bot_data["fx_client"] = (
        TwelveDataClient(settings.fx_api_key) if settings.fx_api_key else None
    )
    app.bot_data["news_client"] = (
        FinnhubNewsClient(settings.news_api_key) if settings.news_api_key else None
    )
    app.bot_data["active_crypto_plans"] = store.get("active_crypto_plans", {})
    app.bot_data["active_fx_plans"] = store.get("active_fx_plans", {})
    app.bot_data["closed_crypto_plans"] = store.get("closed_crypto_plans", [])
    app.bot_data["closed_fx_plans"] = store.get("closed_fx_plans", [])
    app.bot_data["news_items"] = []
    app.bot_data["news_sent_ids"] = set(store.get("news_sent_ids", []))
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("analyze", analyze))
    return app
