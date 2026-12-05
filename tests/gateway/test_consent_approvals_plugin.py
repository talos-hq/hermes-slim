"""#215 — consent-gated sudo: the approver's Telegram tap writes ``<HERMES_HOME>/consent/<id>.approved``.

Contract (ported from zackees/hermes-agent#3, now the bundled ``consent_approvals`` plugin):
* Loaded through real plugin discovery against a temp ``HERMES_HOME``, the plugin's Telegram handler
  turns the configured approver's tap into exactly one ``<id>.approved`` carrying the callback's own
  ``update_id`` / ``message_id``.
* A non-approver, a second press or a tampered request writes nothing new.
* No ``/etc/hermes-consent/config.json``: no decision is ever written and no card is ever sent.
* The decision lands in the home of the profile whose adapter wired the handler, not the ambient one.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from hermes_cli.plugins import discover_plugins, get_plugin_manager
from hermes_constants import reset_hermes_home_override, set_hermes_home_override

APPROVER_ID = 424242
REQUEST_ID = "0123456789abcdef0123456789abcdef"
COMMAND = ["/usr/bin/modprobe", "nvidia"]


class _CallbackQueryHandler:
    def __init__(self, callback, pattern=None):
        self.callback, self.pattern = callback, pattern


class _Button:
    def __init__(self, text, callback_data=None):
        self.text, self.callback_data = text, callback_data


class _Markup:
    def __init__(self, rows):
        self.inline_keyboard = rows


class _Adapter:
    is_connected = True


class _App:
    def __init__(self):
        self.handlers: list = []
        self.bot = SimpleNamespace(send_message=AsyncMock())

    def add_handler(self, handler, group: int = 0):
        self.handlers.append(handler)


@pytest.fixture()
def consent(monkeypatch, tmp_path):
    """Enable the bundled plugin in the temp HERMES_HOME and point the root config at a temp file."""
    home = Path(os.environ["HERMES_HOME"])
    (home / "config.yaml").write_text("plugins:\n  enabled: [consent_approvals]\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules["telegram.ext"], "CallbackQueryHandler", _CallbackQueryHandler, raising=False)
    monkeypatch.setattr(sys.modules["telegram"], "InlineKeyboardButton", _Button, raising=False)
    monkeypatch.setattr(sys.modules["telegram"], "InlineKeyboardMarkup", _Markup, raising=False)
    discover_plugins(force=True)
    # The loader imports the plugin under its own namespace: reach the modules the factory really uses.
    factory = next(f for f, name in get_plugin_manager().get_platform_handler_factories("telegram")
                   if name == "consent_approvals")
    telegram = sys.modules[factory.__module__]
    store = telegram.store

    config = tmp_path / "etc-config.json"
    config.write_text(json.dumps({"telegram_user_id": APPROVER_ID}), encoding="utf-8")
    monkeypatch.setattr(store, "CONFIG_PATH", config)
    yield SimpleNamespace(home=home, config=config, store=store, telegram=telegram)
    telegram.stop_watchers()


def _wire(adapter=None, *, profile_home=None) -> _App:
    """Run every registered Telegram factory the way ``connect()`` does (under ``profile_home``'s
    scope when given, as a secondary profile's adapter connects); return the native app."""
    app = _App()
    factories = get_plugin_manager().get_platform_handler_factories("telegram")
    assert any(name == "consent_approvals" for _f, name in factories)
    token = set_hermes_home_override(profile_home) if profile_home is not None else None
    try:
        for factory, _name in factories:
            factory(app, adapter or _Adapter())
    finally:
        if token is not None:
            reset_hermes_home_override(token)
    return app


def _digest(argv) -> str:
    return hashlib.sha256(b"\0".join(a.encode() for a in argv)).hexdigest()


def _write_request(home: Path, argv=None, *, digest=None) -> Path:
    argv = list(argv or COMMAND)
    directory = home / "consent"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{REQUEST_ID}.json"
    path.write_text(json.dumps({"id": REQUEST_ID, "argv": argv, "argv_sha256": digest or _digest(argv),
                                "reason": "nvidia module missing"}), encoding="utf-8")
    return path


async def _tap(app: _App, data: str, *, user_id=APPROVER_ID, update_id=9001, message_id=77):
    query = MagicMock()
    query.data = data
    query.from_user = SimpleNamespace(id=user_id, first_name="Owner")
    query.message = SimpleNamespace(message_id=message_id)
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update = SimpleNamespace(update_id=update_id, callback_query=query)
    handler = next(h for h in app.handlers if isinstance(h, _CallbackQueryHandler))
    assert handler.pattern == "^ca:"  # scoped: core's catch-all keeps every other button
    await handler.callback(update, None)
    return query


def _decisions(home: Path) -> list[str]:
    return sorted(p.name for p in (home / "consent").iterdir() if not p.name.endswith(".json"))


@pytest.mark.asyncio
async def test_approver_tap_writes_one_approval_with_the_callbacks_ids(consent):
    _write_request(consent.home)
    app = _wire()
    query = await _tap(app, f"ca:approve:{REQUEST_ID}", update_id=9001, message_id=77)
    query.answer.assert_awaited_once_with(text="Approved")  # the plugin's own locale pack resolved

    approved = consent.home / "consent" / f"{REQUEST_ID}.approved"
    assert _decisions(consent.home) == [approved.name]
    payload = json.loads(approved.read_text(encoding="utf-8"))
    assert {k: payload[k] for k in ("id", "update_id", "message_id", "approver_telegram_user_id")} == {
        "id": REQUEST_ID, "update_id": 9001, "message_id": 77, "approver_telegram_user_id": APPROVER_ID}
    assert payload["argv_sha256"] == consent.store.argv_digest(COMMAND) and payload["approved_at"]
    assert approved.stat().st_mode & 0o777 == 0o600

    # A second press (even a deny) cannot replace or add a decision: first tap wins.
    before = approved.read_bytes()
    query = await _tap(app, f"ca:deny:{REQUEST_ID}", update_id=9002, message_id=77)
    assert _decisions(consent.home) == [approved.name] and approved.read_bytes() == before
    query.answer.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["stranger", "tampered", "no_root_config"])
async def test_refused_taps_write_nothing(consent, case):
    _write_request(consent.home, digest="0" * 64 if case == "tampered" else None)
    if case == "no_root_config":
        consent.config.unlink()
    app = _wire()
    query = await _tap(app, f"ca:approve:{REQUEST_ID}", user_id=999 if case == "stranger" else APPROVER_ID)
    assert _decisions(consent.home) == []
    query.answer.assert_awaited()


@pytest.mark.asyncio
async def test_pending_request_is_announced_once_to_the_approver_and_not_without_config(consent):
    _write_request(consent.home)
    adapter = _Adapter()
    app = _wire(adapter)

    await consent.telegram.announce_pending(consent.home, adapter)
    await consent.telegram.announce_pending(consent.home, adapter)
    app.bot.send_message.assert_awaited_once()
    kwargs = app.bot.send_message.await_args.kwargs
    assert kwargs["chat_id"] == str(APPROVER_ID) and "/usr/bin/modprobe nvidia" in kwargs["text"]
    assert [b.callback_data for b in kwargs["reply_markup"].inline_keyboard[0]] == [
        f"ca:approve:{REQUEST_ID}", f"ca:deny:{REQUEST_ID}"]

    consent.config.unlink()
    other = _Adapter()
    other_app = _wire(other)
    await consent.telegram.announce_pending(consent.home, other)
    other_app.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_decision_lands_in_the_wiring_profiles_home(consent, tmp_path):
    secondary = tmp_path / "profiles" / "work"
    secondary.mkdir(parents=True)
    _write_request(secondary)
    app = _wire(profile_home=secondary)  # connect() of a secondary profile's adapter
    await _tap(app, f"ca:approve:{REQUEST_ID}")  # the PTB callback runs with no profile bound
    assert _decisions(secondary) == [f"{REQUEST_ID}.approved"]
    assert not (consent.home / "consent").exists()
