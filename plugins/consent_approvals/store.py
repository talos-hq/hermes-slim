"""On-disk half of consent-gated sudo (the ``hermes-sudo-consent`` skill).

The agent writes ``<HERMES_HOME>/consent/<id>.json`` with ``hermes_consent_agent.py request``; the
root helper (``hermes-consent-exec``) refuses that argv until a matching ``<id>.approved`` exists and
then re-checks the approver id, the TTL, the single-use claim and the argv hash itself.

This module is the only writer of ``<id>.approved``, and its only caller is the Telegram button-tap
handler, which passes the *real* ``update_id`` / ``message_id`` of the ``callback_query`` Telegram
delivered. That makes the record evidence of a human tap rather than an agent assertion: no tool, no
agent-side command and no CLI entry point reaches :func:`record_decision`.

Every function takes the owning profile's ``home`` explicitly: the callers run outside a turn (a PTB
callback, a watcher tick), where an ambient ``get_hermes_home()`` would read the launch profile.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)

# Root-owned; names the one Telegram user allowed to approve. Missing => nothing is ever approved.
CONFIG_PATH = Path("/etc/hermes-consent/config.json")
# Same shape the agent CLI (check_id) and the root helper enforce.
CONSENT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
DECISIONS = ("approve", "deny")
REQUEST_SUFFIX = ".json"
_DECISION_SUFFIX = {"approve": ".approved", "deny": ".denied"}


class ConsentRefused(Exception):
    """The tap cannot become a decision; ``str(exc)`` is the machine-readable reason."""


def consent_dir(home: Path) -> Path:
    return Path(home) / "consent"


def argv_digest(argv: Sequence[str]) -> str:
    """Must match ``hermes_consent_exec.argv_digest`` byte for byte."""
    return hashlib.sha256(b"\0".join(arg.encode("utf-8") for arg in argv)).hexdigest()


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def configured_approver() -> Optional[str]:
    """Telegram user id string from the root config, or None when absent/unreadable (fail closed)."""
    raw = (_read_json(CONFIG_PATH) or {}).get("telegram_user_id")
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        return None
    return str(raw).strip() or None


def is_authorized_approver(user_id: Any) -> bool:
    approver = configured_approver()
    return bool(approver) and str(user_id if user_id is not None else "").strip() == approver


def load_request(home: Path, request_id: str) -> Optional[dict[str, Any]]:
    if not CONSENT_ID_RE.match(str(request_id or "")):
        return None
    return _read_json(consent_dir(home) / f"{request_id}{REQUEST_SUFFIX}")


def decision_path(home: Path, request_id: str, decision: str) -> Path:
    return consent_dir(home) / f"{request_id}{_DECISION_SUFFIX[decision]}"


def has_decision(home: Path, request_id: str) -> bool:
    return any(decision_path(home, request_id, d).exists() for d in DECISIONS)


def pending_requests(home: Path) -> list[dict[str, Any]]:
    """Requests with no decision yet, oldest name first; a malformed one is skipped, not fatal."""
    pending = []
    for path in sorted(consent_dir(home).glob(f"*{REQUEST_SUFFIX}")):
        request_id = path.stem
        if not CONSENT_ID_RE.match(request_id) or has_decision(home, request_id):
            continue
        request = _read_json(path)
        if request is not None and request.get("id") == request_id:
            pending.append(request)
    return pending


def _as_id(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ConsentRefused(f"bad_{label}_id")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ConsentRefused(f"bad_{label}_id") from None
    if number < 0:
        raise ConsentRefused(f"bad_{label}_id")
    return number


def _create_exclusive(destination: Path, payload: dict[str, Any]) -> Optional[Path]:
    """Write ``payload`` to ``destination`` only if it does not exist yet.

    ``os.link`` fails with EEXIST instead of replacing, so two taps racing on the same message can
    never mint two decisions and a re-tap cannot overwrite the original approver/update ids.
    """
    directory = destination.parent
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = directory / f".{destination.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, destination)
        except FileExistsError:
            return None
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def _intact_digest(request: Optional[dict[str, Any]]) -> str:
    if request is None:
        raise ConsentRefused("no_request")
    argv = request.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
        raise ConsentRefused("request_tampered")
    digest = argv_digest(argv)
    if request.get("argv_sha256") != digest:
        # Changed after it was written: the human would approve an argv the agent never showed them.
        raise ConsentRefused("request_tampered")
    return digest


def record_decision(
    home: Path, action: str, request_id: str, *, approver_id: Any, update_id: Any, message_id: Any,
) -> Optional[Path]:
    """Record one human tap as ``<id>.approved`` / ``<id>.denied``.

    Returns the path, or None when a decision already exists (first tap wins). Raises
    :class:`ConsentRefused` for anything that is not a well-formed approver tap on an intact request.
    """
    if action not in DECISIONS:
        raise ConsentRefused("bad_action")
    if not CONSENT_ID_RE.match(str(request_id or "")):
        raise ConsentRefused("bad_id")
    if not is_authorized_approver(approver_id):
        raise ConsentRefused("not_approver")
    approver = _as_id(approver_id, "approver")
    update = _as_id(update_id, "update")
    message = _as_id(message_id, "message")
    digest = _intact_digest(load_request(home, request_id))
    if has_decision(home, request_id):
        return None
    payload: dict[str, Any] = {
        "id": request_id, "approver_telegram_user_id": approver, "update_id": update,
        "message_id": message, "argv_sha256": digest,
        "approved_at" if action == "approve" else "denied_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    path = _create_exclusive(decision_path(home, request_id, action), payload)
    if path is not None:
        logger.info("consent %s id=%s approver=%s update=%s message=%s",
                    action, request_id, approver, update, message)
    return path
