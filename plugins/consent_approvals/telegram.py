"""Telegram half: the ``ca:approve|deny:<id>`` card, its tap handler, and the pending-request watcher.

Wired through ``ctx.register_telegram_handler``, so the factory runs at ``connect()`` (and on a
late re-wire) under the adapter's owning profile scope. That home is captured once there and passed
explicitly to every later read and write: PTB callbacks and the watcher run with no turn on the
stack, where the ambient home would be the launch profile's.
"""

from __future__ import annotations

import asyncio
import html
import logging
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from agent.i18n import t
from hermes_constants import get_hermes_home, reset_hermes_home_override, set_hermes_home_override

from . import store

logger = logging.getLogger(__name__)

CALLBACK_PATTERN = r"^ca:"
INITIAL_DELAY_S = 5.0
POLL_SECONDS = 10.0
_TOAST_LIMIT = 200

# adapter -> {"app": live PTB Application, "task": watcher, "announced": ids already carded}
_STATE: weakref.WeakKeyDictionary[Any, dict[str, Any]] = weakref.WeakKeyDictionary()


@contextmanager
def _profile_scope(home: Path):
    """Bind the owning profile for ``t()`` (display.language) and anything else home-aware."""
    token = set_hermes_home_override(home)
    try:
        yield
    finally:
        reset_hermes_home_override(token)


def _card(request: dict[str, Any]) -> tuple[str, list[list[tuple[str, str]]]]:
    request_id = str(request["id"])
    command = " ".join(str(arg) for arg in request.get("argv") or [])
    text = (f"🔐 <b>{html.escape(t('consent_approvals.header'))}</b>\n\n<pre>{html.escape(command)}</pre>\n\n"
            f"<b>{html.escape(t('consent_approvals.reason_label'))}:</b> {html.escape(str(request.get('reason') or ''))}")
    buttons = [[(t("consent_approvals.approve"), f"ca:approve:{request_id}"),
                (t("consent_approvals.deny"), f"ca:deny:{request_id}")]]
    return text, buttons


def _outcome(action: str, path: Any, user: str) -> tuple[str, str]:
    """(toast, replacement card text) for a recorded tap; ``path`` None means first tap already won."""
    if path is None:
        return t("consent_approvals.already"), t("consent_approvals.already_detail")
    if action == "approve":
        return t("consent_approvals.approved"), t("consent_approvals.resolved_approved", user=user)
    return t("consent_approvals.denied"), t("consent_approvals.resolved_denied", user=user)


async def handle_tap(home: Path, update: Any) -> None:
    """``ca:<approve|deny>:<id>``: write the decision from the tap's own ``update_id``/``message_id``."""
    query = update.callback_query
    parts = str(query.data or "").split(":", 2)
    with _profile_scope(home):
        if len(parts) != 3 or parts[1] not in store.DECISIONS:
            await query.answer(text=t("consent_approvals.invalid"))
            return
        action, request_id = parts[1], parts[2]
        user = getattr(query, "from_user", None)
        user_id = getattr(user, "id", None)
        if not store.is_authorized_approver(user_id):
            logger.warning("refused consent tap for %s: user %s is not the configured approver", request_id, user_id)
            await query.answer(text=t("consent_approvals.not_approver")[:_TOAST_LIMIT])
            return
        try:
            path = store.record_decision(
                home, action, request_id, approver_id=user_id, update_id=getattr(update, "update_id", None),
                message_id=getattr(getattr(query, "message", None), "message_id", None))
        except store.ConsentRefused as exc:
            logger.warning("consent %s for %s refused: %s", action, request_id, exc)
            toast = edit = t("consent_approvals.refused", reason=str(exc))
        else:
            toast, edit = _outcome(action, path, getattr(user, "first_name", None) or str(user_id))
        await query.answer(text=toast[:_TOAST_LIMIT])
        try:
            await query.edit_message_text(text=html.escape(edit), parse_mode="HTML")
        except Exception as exc:  # health: allow BLE001 -- the decision is on disk; a stale card is cosmetic
            logger.debug("consent card edit failed: %s", exc)


async def announce_pending(home: Path, adapter: Any) -> None:
    """Send one card per undecided request; a failed send retries next tick."""
    state = _STATE.get(adapter)
    approver = store.configured_approver()
    if state is None or not approver or not getattr(adapter, "is_connected", False):
        return
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    with _profile_scope(home):
        for request in store.pending_requests(home):
            request_id = str(request["id"])
            if request_id in state["announced"]:
                continue
            text, rows = _card(request)
            markup = InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=data) for label, data in row]
                                           for row in rows])
            try:
                await state["app"].bot.send_message(chat_id=approver, text=text, parse_mode="HTML",
                                                    reply_markup=markup)
            except Exception as exc:  # health: allow BLE001 -- network/API failure: retry next tick
                logger.warning("consent request %s: card send failed (%s); retrying next tick", request_id, exc)
                continue
            state["announced"].add(request_id)
            logger.info("consent request %s announced to approver %s", request_id, approver)


async def _watch(home: Path, adapter_ref: weakref.ref[Any]) -> None:
    await asyncio.sleep(INITIAL_DELAY_S)
    while (adapter := adapter_ref()) is not None:
        try:
            await announce_pending(home, adapter)
        except Exception as exc:  # health: allow BLE001 -- a bad request file must never kill the watcher
            logger.debug("consent watcher tick failed: %s", exc)
        del adapter
        await asyncio.sleep(POLL_SECONDS)


def wire(app: Any, adapter: Any) -> None:
    """``register_telegram_handler`` factory: the scoped tap handler plus one watcher per adapter."""
    from telegram.ext import CallbackQueryHandler

    home = get_hermes_home()  # connect()/re-wire run under the owning profile's scope

    async def _on_tap(update, _context):
        await handle_tap(home, update)

    app.add_handler(CallbackQueryHandler(_on_tap, pattern=CALLBACK_PATTERN))
    state = _STATE.setdefault(adapter, {"announced": set(), "task": None})
    state["app"] = app  # a rebuilt native client replaces the one the watcher sends through
    if state["task"] is None or state["task"].done():
        state["task"] = asyncio.get_running_loop().create_task(
            _watch(home, weakref.ref(adapter)), name="consent_approvals:watcher")


def stop_watchers() -> None:
    for state in list(_STATE.values()):
        task = state.get("task")
        if task is not None and not task.done():
            task.cancel()
    _STATE.clear()
