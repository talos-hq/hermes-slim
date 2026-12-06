"""Consent-gated sudo approvals from a Telegram button tap (see ``store`` and ``telegram``)."""

from __future__ import annotations

from pathlib import Path


def register(ctx) -> None:
    from . import telegram

    ctx.register_locale_dir(Path(__file__).parent / "locales")
    ctx.register_telegram_handler(telegram.wire)
    ctx.on_unload(telegram.stop_watchers)
