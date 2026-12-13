import asyncio
import logging
from types import SimpleNamespace

from holm.telegram_bot import _authorized, _log_incoming_update


def test_unauthorized_telegram_command_is_logged(caplog):
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=987654321))
    settings = SimpleNamespace(allowed_chat_ids={123456789})

    with caplog.at_level(logging.WARNING, logger="holm.telegram_bot"):
        assert _authorized(update, settings) is False

    assert "Rejected Telegram command" in caplog.text
    assert "chat_id=987654321" in caplog.text
    assert "allowlist_size=1" in caplog.text


def test_authorized_telegram_command_is_not_logged(caplog):
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=123456789))
    settings = SimpleNamespace(allowed_chat_ids={123456789})

    with caplog.at_level(logging.WARNING, logger="holm.telegram_bot"):
        assert _authorized(update, settings) is True

    assert "Rejected Telegram command" not in caplog.text


def test_incoming_telegram_update_is_logged_without_private_content(caplog):
    update = SimpleNamespace(
        update_id=42,
        effective_message=SimpleNamespace(text="/status"),
    )

    with caplog.at_level(logging.INFO, logger="holm.telegram_bot"):
        asyncio.run(_log_incoming_update(update, None))

    assert "Received Telegram update: update_id=42" in caplog.text
    assert "message_type=SimpleNamespace" in caplog.text
    assert "/status" not in caplog.text
