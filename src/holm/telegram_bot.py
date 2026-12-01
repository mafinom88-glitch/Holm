from __future__ import annotations

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from holm.config import Settings
from holm.safety import safety_status


def _authorized(update: Update, settings: Settings) -> bool:
    chat = update.effective_chat
    return bool(settings.allowed_chat_ids and chat and chat.id in settings.allowed_chat_ids)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    await update.effective_message.reply_text(
        "Holm is online in READ-ONLY mode. Commands: /status, /analyze SYMBOL. "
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
        "FX/XAU feed requires a configured read-only provider."
    )


async def analyze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.application.bot_data["settings"]
    if not _authorized(update, settings):
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /analyze BTCUSDT")
        return
    symbol = context.args[0].upper()
    if not symbol.isalnum() or len(symbol) > 20:
        await update.effective_message.reply_text("Invalid symbol.")
        return
    await update.effective_message.reply_text(
        f"Analysis request received for {symbol}. Live data validation and analysis are not "
        "yet connected to this command; no signal is being issued."
    )


def build_application(settings: Settings) -> Application:
    if not settings.telegram_token or not settings.allowed_chat_ids:
        raise RuntimeError("HOLM_TELEGRAM_TOKEN and allowlisted HOLM_TELEGRAM_CHAT_IDS are required")
    app = Application.builder().token(settings.telegram_token).build()
    app.bot_data["settings"] = settings
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("analyze", analyze))
    return app
