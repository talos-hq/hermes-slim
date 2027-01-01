"""Verify the encrypted sidecar before replaying a protected transcript."""

import importlib.util
import json
import logging
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Optional, cast

if TYPE_CHECKING:
    from persistence.sqlite._holder import StoreHolder

logger = logging.getLogger(__name__)

REPLAY_BINDING_KEY = "replay_binding"
_MASTER_KEY_ENV = "HERMES_CONVO_SAFE_MASTER_KEY"
_LITERAL_KEYS_ENV = "HERMES_CONVO_SAFE_LITERAL_KEYS"
_REPLAY_MARKERS = re.compile(r"(\[\[CONVO_SAFE:[^\n]*?\]\])")
_VALID_MODES = frozenset({"one_way", "keybox", "off"})


@dataclass(frozen=True)
class ConvoSafeSettings:
    mode: Literal["one_way", "keybox", "off"] = "one_way"
    redact_email: bool = True
    redact_long_ids: bool = True


@dataclass(frozen=True)
class ConvoSafeStatus:
    configured_mode: str
    active_mode: str
    package_installed: bool
    has_one_way: bool
    has_keybox_replay: bool
    master_key_configured: bool
    redact_email: bool
    redact_long_ids: bool
    warning: Optional[str] = None


def load_convo_safe_settings() -> ConvoSafeSettings:
    """Read per-profile ``convo_safe`` settings from config.yaml without creating dirs or raising."""
    try:
        from hermes_cli.config import get_config_path, load_config_readonly

        if not get_config_path().is_file():
            return ConvoSafeSettings()
        cfg = load_config_readonly().get("convo_safe")
    except Exception:  # health: allow BLE001 -- invalid or unreadable config falls back to default one_way settings
        cfg = None
    if not isinstance(cfg, dict):
        return ConvoSafeSettings()
    raw_mode = str(cfg.get("mode", "one_way") or "one_way").strip().lower()
    mode: Literal["one_way", "keybox", "off"] = raw_mode if raw_mode in _VALID_MODES else "one_way"  # type: ignore[assignment]
    return ConvoSafeSettings(
        mode=mode,
        redact_email=bool(cfg.get("redact_email", True)),
        redact_long_ids=bool(cfg.get("redact_long_ids", True)),
    )


def convo_safe_capabilities() -> dict[str, bool]:
    """Probe whether ``convo_safe`` and its one-way / Keybox replay APIs are available."""
    try:
        import convo_safe
    except ImportError:
        return {"installed": False, "has_one_way": False, "has_keybox_replay": False}
    has_one_way = callable(getattr(convo_safe, "redact_one_way", None)) and callable(
        getattr(convo_safe, "redact_json_one_way", None)
    )
    has_keybox_replay = False
    try:
        from convo_safe.replay import open_bound_replay

        has_keybox_replay = callable(open_bound_replay)
    except ImportError:
        has_keybox_replay = False
    return {
        "installed": True,
        "has_one_way": has_one_way,
        "has_keybox_replay": has_keybox_replay,
    }


def _read_master_key_for_status() -> str:
    """Read the profile's Keybox master key without leaking another profile's env under multiplexing."""
    from agent.secret_scope import UnscopedSecretError
    from hermes_cli.config import get_env_value, load_env

    try:
        return get_env_value(_MASTER_KEY_ENV) or ""
    except UnscopedSecretError:
        return load_env().get(_MASTER_KEY_ENV) or ""


def convo_safe_startup_status() -> ConvoSafeStatus:
    """Compute the active convo-safe protection mode for the current profile scope."""
    settings = load_convo_safe_settings()
    caps = convo_safe_capabilities()
    # Keyless one_way and off modes never require or read HERMES_CONVO_SAFE_MASTER_KEY.
    raw_key = _read_master_key_for_status() if settings.mode == "keybox" else ""
    master_key_ok = len(raw_key) == 64
    if settings.mode == "off":
        return ConvoSafeStatus(
            configured_mode="off",
            active_mode="off",
            package_installed=caps["installed"],
            has_one_way=caps["has_one_way"],
            has_keybox_replay=caps["has_keybox_replay"],
            master_key_configured=master_key_ok,
            redact_email=settings.redact_email,
            redact_long_ids=settings.redact_long_ids,
        )
    if settings.mode == "keybox":
        if not caps["has_keybox_replay"]:
            return ConvoSafeStatus(
                configured_mode="keybox",
                active_mode="unavailable",
                package_installed=caps["installed"],
                has_one_way=caps["has_one_way"],
                has_keybox_replay=False,
                master_key_configured=master_key_ok,
                redact_email=settings.redact_email,
                redact_long_ids=settings.redact_long_ids,
                warning="convo_safe.mode is 'keybox' but convo_safe.replay.open_bound_replay is unavailable; "
                        "install with `hermes sessions install-convo-safe`",
            )
        if not master_key_ok:
            return ConvoSafeStatus(
                configured_mode="keybox",
                active_mode="keybox_missing_key",
                package_installed=True,
                has_one_way=caps["has_one_way"],
                has_keybox_replay=True,
                master_key_configured=False,
                redact_email=settings.redact_email,
                redact_long_ids=settings.redact_long_ids,
                warning="convo_safe.mode is 'keybox' but HERMES_CONVO_SAFE_MASTER_KEY is unset or invalid; "
                        "protected sessions will fail closed until provisioned in .env",
            )
        return ConvoSafeStatus(
            configured_mode="keybox",
            active_mode="keybox",
            package_installed=True,
            has_one_way=caps["has_one_way"],
            has_keybox_replay=True,
            master_key_configured=True,
            redact_email=settings.redact_email,
            redact_long_ids=settings.redact_long_ids,
        )
    if caps["has_one_way"]:
        return ConvoSafeStatus(
            configured_mode="one_way",
            active_mode="one_way",
            package_installed=True,
            has_one_way=True,
            has_keybox_replay=caps["has_keybox_replay"],
            master_key_configured=master_key_ok,
            redact_email=settings.redact_email,
            redact_long_ids=settings.redact_long_ids,
        )
    return ConvoSafeStatus(
        configured_mode="one_way",
        active_mode="unavailable",
        package_installed=caps["installed"],
        has_one_way=False,
        has_keybox_replay=caps["has_keybox_replay"],
        master_key_configured=master_key_ok,
        redact_email=settings.redact_email,
        redact_long_ids=settings.redact_long_ids,
        warning="convo-safe wheel with one-way redaction is not installed; "
                "install with `hermes sessions install-convo-safe`",
    )


def log_convo_safe_startup_status(
    profile_name: Optional[str] = None,
    *,
    target_logger: Optional[logging.Logger] = None,
) -> ConvoSafeStatus:
    """Log the active convo-safe protection mode once at startup."""
    log = target_logger or logger
    status = convo_safe_startup_status()
    prefix = f"[profile={profile_name}] " if profile_name else ""
    if status.active_mode == "one_way":
        log.info(
            "%sconvo-safe protection active: mode=one_way (redact_email=%s, redact_long_ids=%s, no master key required)",
            prefix, status.redact_email, status.redact_long_ids,
        )
    elif status.active_mode == "keybox":
        log.info(
            "%sconvo-safe protection active: mode=keybox (master key present, replay sidecar supported)",
            prefix,
        )
    elif status.active_mode == "off":
        log.info("%sconvo-safe protection disabled (convo_safe.mode=off)", prefix)
    else:
        log.warning("%sconvo-safe protection inactive (mode=%s): %s", prefix, status.active_mode, status.warning)
    return status


_SURROGATE_RE = re.compile(r"[\ud800-\udfff]+")


class OneWayProjector:
    """Keyless one-way convo-safe projector (no Keybox sidecar, no master key, no restore)."""

    is_one_way = True

    def __init__(self, *, redact_email: bool = True, redact_long_ids: bool = True) -> None:
        import convo_safe

        self._redact_one_way = convo_safe.redact_one_way
        self._redact_json_one_way = convo_safe.redact_json_one_way
        self.redact_email = redact_email
        self.redact_long_ids = redact_long_ids

    def redact_text(self, text: str) -> str:
        if not _SURROGATE_RE.search(text):
            return self._redact_one_way(
                text, redact_email=self.redact_email, redact_long_ids=self.redact_long_ids
            )
        # PyO3 rejects lone UTF-16 surrogates when bridging to Rust str; redact only
        # the valid UTF-8 spans around them so surrogate-safe admission paths never crash.
        parts = _SURROGATE_RE.split(text)
        seps = _SURROGATE_RE.findall(text)
        out = []
        for idx, part in enumerate(parts):
            if part:
                out.append(
                    self._redact_one_way(
                        part, redact_email=self.redact_email, redact_long_ids=self.redact_long_ids
                    )
                )
            if idx < len(seps):
                out.append(seps[idx])
        return "".join(out)

    def redact_json(self, raw_json: str) -> str:
        if not _SURROGATE_RE.search(raw_json):
            return self._redact_json_one_way(
                raw_json, redact_email=self.redact_email, redact_long_ids=self.redact_long_ids
            )
        safe = raw_json.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
        return self._redact_json_one_way(
            safe, redact_email=self.redact_email, redact_long_ids=self.redact_long_ids
        )


def active_one_way_projector() -> Optional[OneWayProjector]:
    """Return a keyless one-way projector when default one-way mode is enabled and installed."""
    settings = load_convo_safe_settings()
    if settings.mode != "one_way":
        return None
    if not convo_safe_capabilities()["has_one_way"]:
        return None
    return OneWayProjector(
        redact_email=settings.redact_email,
        redact_long_ids=settings.redact_long_ids,
    )


class ProtectedReplayError(RuntimeError):
    """A protected transcript could not be authenticated for replay."""


def replay_log_path(db_path: Path, session_id: str) -> Path:
    """Derive a profile-local log path without trusting a stored filename."""
    filename = sha256(session_id.encode("utf-8")).hexdigest() + ".jsonl"
    return db_path.parent / "protected-transcripts" / filename


def require_plaintext_fallback_allowed(db_path: Path, session_id: str) -> None:
    """Block plaintext diversion when Keybox opt-in, a master key, or replay files are present."""
    from hermes_cli.config import get_env_value

    if (
        load_convo_safe_settings().mode == "keybox"
        or get_env_value(_MASTER_KEY_ENV)
        or _has_replay_files(db_path, session_id)
    ):
        raise ProtectedReplayError("Protected transcript requires a verified fallback")


def _has_replay_files(db_path: Path, session_id: str) -> bool:
    log = replay_log_path(db_path, session_id)
    for path in (log.with_name(log.name + ".keybox.sqlite"), log.with_suffix(".binding.json")):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise ProtectedReplayError("Transcript protection could not be checked") from None
        return True
    return False


def require_replay_binding_if_recorded(db_path, session_id):
    """Reject an apparently unbound session when there is durable protection evidence."""
    if db_path is not None and session_id and _has_replay_files(db_path, session_id):
        raise ProtectedReplayError("Protected transcript is missing its saved replay binding")


def _text_fields(messages):
    pending = list(messages)
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            pending.extend(value)
            for name, item in value.items():
                if name == "arguments" and isinstance(item, str) and "[[CONVO_SAFE:" in item:
                    try:
                        item = json.loads(item)
                    except ValueError:
                        pass
                pending.append(item)
        elif isinstance(value, (list, tuple)):
            pending.extend(value)


def resolve_store_db_path(store):
    """Resolve the local SQLite path for a Persistence handle, SQLiteStore, StoreHolder, or SessionDB."""
    if store is None:
        return None
    path = getattr(store, "db_path", None)
    if isinstance(path, Path):
        return path
    holder_attr = getattr(store, "holder", None)
    if callable(holder_attr):
        try:
            holder = holder_attr()
        except Exception:
            holder = None
        holder_path = getattr(holder, "db_path", None)
        if holder is not None and isinstance(holder_path, Path):
            return holder_path
    scope = getattr(store, "scope", None)
    if scope is not None:
        from persistence_assembly import store_location

        return store_location(scope)
    inner = getattr(store, "_store", None)
    if inner is not None and inner is not store:
        return resolve_store_db_path(inner)
    return None


def get_store_model_config_value(store, session_id, key, default=None):
    """Read one model_config key across Persistence handles, StoreHolder, SessionDB, or test doubles."""
    if store is None or not session_id:
        return default
    lookup = getattr(store, "get_session_model_config_value", None)
    if callable(lookup):
        return lookup(session_id, key, default)
    sessions = getattr(store, "sessions", None)
    repo_lookup = getattr(sessions, "get_model_config_value", None)
    if callable(repo_lookup):
        return repo_lookup(session_id, key, default)
    if hasattr(store, "_read_ctx"):
        from persistence.sqlite.conversation._store.sessions import get_session_model_config_value

        return get_session_model_config_value(store, session_id, key, default)
    inner = getattr(store, "_store", None)
    if inner is not None and inner is not store:
        return get_store_model_config_value(inner, session_id, key, default)
    return default


def resolve_sqlite_holder(store) -> "StoreHolder | None":
    """Extract the SQLite StoreHolder from a Persistence handle, SQLiteStore, StoreHolder, or SessionDB."""
    if store is None:
        return None
    if hasattr(store, "_execute_write") and hasattr(store, "db_path"):
        return cast("StoreHolder", store)
    holder_attr = getattr(store, "holder", None)
    if callable(holder_attr):
        return cast("StoreHolder | None", holder_attr())
    bound = getattr(store, "_bound_store", None)
    if callable(bound):
        return resolve_sqlite_holder(bound())
    inner = getattr(store, "_store", None)
    if inner is not None and inner is not store:
        return resolve_sqlite_holder(inner)
    return None


def validate_replay_history(db, session_id, session_ids, messages):
    """Require a bound resume when the loaded lineage contains protected history."""
    missing = object()
    db_path = resolve_store_db_path(db)
    binding = get_store_model_config_value(db, session_id, REPLAY_BINDING_KEY, missing)
    if binding is not missing:
        verify_protected_replay(db_path, session_id, binding, messages)
    elif any(
        ancestor != session_id
        and (get_store_model_config_value(db, ancestor, REPLAY_BINDING_KEY, missing) is not missing
             or (db_path is not None and _has_replay_files(db_path, ancestor)))
        for ancestor in session_ids
    ):
        raise ProtectedReplayError("Protected transcript lineage has no replay binding")
    else:
        require_replay_binding_if_recorded(db_path, session_id)


def _master_key():
    from hermes_cli.config import get_env_value

    serialized_key = get_env_value(_MASTER_KEY_ENV) or ""
    if len(serialized_key) != 64:
        raise ValueError("invalid Keybox key length")
    return bytes.fromhex(serialized_key)


def open_unbound_sidecar(path):
    """Read identity from a freshly created sidecar during publication."""
    from convo_safe import Keybox

    return Keybox.open_replay(path, _master_key())


def fork_replay_config(db_path, keybox, child_id, model_config):
    """Prepare a distinct authenticated child binding before its row is published."""
    if keybox is None:
        return model_config
    from convo_safe.replay import replay_binding

    child_log = replay_log_path(db_path, child_id)
    try:
        keybox.fork_replay(child_log)
        child = open_unbound_sidecar(child_log)
        return {**(model_config or {}), REPLAY_BINDING_KEY: replay_binding(child)}
    except (OSError, ValueError, RuntimeError):
        raise ProtectedReplayError("Protected replay child could not be prepared") from None


def _open_sidecar(db_path, session_id, binding, *, writable=False):
    try:
        from convo_safe.replay import open_bound_replay

        return open_bound_replay(replay_log_path(db_path, session_id), _master_key(), binding, writable=writable)
    except (ImportError, OSError, ValueError, RuntimeError):
        raise ProtectedReplayError("Protected transcript replay could not be verified") from None


def verify_protected_replay(db_path, session_id, binding, messages):
    """Authenticate the exact sidecar and the references in saved messages."""
    keybox = _open_sidecar(db_path, session_id, binding)
    try:
        for value in _text_fields(messages):
            keybox.validate_references(keybox.replay_session, value)
    except (ImportError, OSError, ValueError, RuntimeError):
        raise ProtectedReplayError("Protected transcript replay could not be verified") from None


def transcript_write_keybox(db_path, conn, session_id):
    """Resolve the active projector in the same SQLite transaction as the transcript write."""
    from persistence.sqlite.conversation._store.sessions import _parse_model_config

    row = conn.execute("SELECT model_config FROM sessions WHERE id = ?", (session_id,)).fetchone()
    config = _parse_model_config(row[0]) if row is not None else {}
    if REPLAY_BINDING_KEY in config:
        from persistence.protected_replay_fallback import remember_fallback_binding

        binding = config[REPLAY_BINDING_KEY]
        keybox = _open_sidecar(db_path, session_id, binding, writable=True)
        remember_fallback_binding(db_path, session_id, binding)
        return keybox
    require_replay_binding_if_recorded(db_path, session_id)
    return active_one_way_projector()


_NATIVE_EVENT_TEXT_FIELDS = frozenset({"text", "reply_to_text", "channel_prompt", "channel_context"})
_ADMISSION_STRUCTURAL_ENVELOPES = frozenset({
    "attachments_v1",
    "cli_turn_v1",
    "display_v1",
    "kanban_card_v1",
    "local_automation_v1",
    "local_operator_v1",
    "surface_v1",
})


def _project_native_envelope(keybox, envelope):
    """Project only free-text content inside ``native_text_v1``, never routing, identity,
    authorization, provenance, or media-reference fields.

    ``restore_native`` and ``check_native_route`` re-read ``source``, ``route``, ``provenance``,
    ``media``, and ``event`` IDs directly from the stored admission row without restoring
    placeholders. Redacting 9+ digit IDs or emails there (e.g. Telegram/Discord/WhatsApp user
    and chat IDs in default one-way mode) permanently destroys authorization and pauses every
    conversation with ``permission_denied (user_not_authorized)``.
    """
    projected = dict(envelope)
    if "text" in projected:
        projected["text"] = _project_value(keybox, projected["text"])
    event = projected.get("event")
    if isinstance(event, dict):
        projected_event = dict(event)
        for field in _NATIVE_EVENT_TEXT_FIELDS:
            if field in projected_event:
                projected_event[field] = _project_value(keybox, projected_event[field])
        projected["event"] = projected_event
    return projected


def _project_api_turn_envelope(keybox, envelope):
    """Project conversation ``history`` inside ``api_turn_v1`` while preserving structural fields."""
    projected = dict(envelope)
    if projected.get("history") is not None:
        projected["history"] = _project_value(keybox, projected["history"])
    return projected


def project_admission_payload(keybox, payload: dict[str, Any]) -> dict[str, Any]:
    """Project user-authored text in a ``session_admissions`` payload without mutating
    routing, identity, authorization, provenance, media, or protocol envelope fields."""
    if keybox is None:
        return payload
    if not isinstance(payload, dict):
        return _project_value(keybox, payload)
    projected = {}
    for key, value in payload.items():
        if key == "native_text_v1" and isinstance(value, dict):
            projected[key] = _project_native_envelope(keybox, value)
        elif key == "api_turn_v1" and isinstance(value, dict):
            projected[key] = _project_api_turn_envelope(keybox, value)
        elif key in _ADMISSION_STRUCTURAL_ENVELOPES:
            projected[key] = value
        else:
            projected[key] = _project_value(keybox, value)
    return projected


def project_session_admission(db, conn, session_id, payload, *, model_config=None):
    """Project a ``session_admissions`` payload under the session's active projector."""
    if payload is None:
        return None
    db_path = resolve_store_db_path(db)
    if model_config and REPLAY_BINDING_KEY in model_config:
        keybox = _open_sidecar(db_path, session_id, model_config[REPLAY_BINDING_KEY], writable=True)
    else:
        keybox = transcript_write_keybox(db_path, conn, session_id)
    return project_admission_payload(keybox, payload)


def project_session_prompt(db, conn, session_id, prompt, *, model_config=None):
    """Use the current binding, or the binding being published with a new child."""
    if prompt is None:
        return None
    db_path = resolve_store_db_path(db)
    if model_config and REPLAY_BINDING_KEY in model_config:
        keybox = _open_sidecar(db_path, session_id, model_config[REPLAY_BINDING_KEY], writable=True)
    else:
        keybox = transcript_write_keybox(db_path, conn, session_id)
    return prompt if keybox is None else _project_value(keybox, prompt)


def project_replay_text(keybox, text):
    """Apply automatic detection and exact matches for opted-in profile secrets."""
    from hermes_cli.config import get_env_value

    one_way = bool(getattr(keybox, "is_one_way", False))
    configured = get_env_value(_LITERAL_KEYS_ENV)
    if not configured:
        if one_way:
            return keybox.redact_text(text)
        return keybox.redact_model_text(keybox.replay_session, text, redact_email=True)
    values = set()
    for name in configured.split(","):
        name = name.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ProtectedReplayError("Protected literal redaction key list is invalid")
        value = get_env_value(name)
        if not value or "[[CONVO_SAFE:" in value:
            raise ProtectedReplayError("A protected literal redaction value is unavailable or invalid")
        values.add(value)
    literals = re.compile("|".join(re.escape(value) for value in sorted(values, key=len, reverse=True)))

    def redact_match(match):
        if one_way:
            return "[REDACTED:CREDENTIAL]"
        return keybox.get_or_create(keybox.replay_session, "CREDENTIAL", match[0])

    parts = _REPLAY_MARKERS.split(text)
    for index in range(0, len(parts), 2):
        parts[index] = literals.sub(redact_match, parts[index])
    joined = "".join(parts)
    if one_way:
        return keybox.redact_text(joined)
    return keybox.redact_model_text(keybox.replay_session, joined, redact_email=True)


def _project_value(keybox, value):
    if isinstance(value, str):
        return project_replay_text(keybox, value)
    if isinstance(value, list):
        return [_project_value(keybox, item) for item in value]
    if isinstance(value, dict):
        one_way = bool(getattr(keybox, "is_one_way", False))
        projected = {}
        for name, item in value.items():
            safe_name = name if one_way else _project_value(keybox, name)
            if safe_name in projected:
                raise ProtectedReplayError("Protected object keys collide after redaction")
            projected[safe_name] = _project_value(keybox, item)
        return projected
    return value


def _project_json_arguments(keybox, serialized: str) -> str:
    """Redact JSON tool arguments while preserving valid JSON and field-key context."""
    if getattr(keybox, "is_one_way", False):
        return keybox.redact_json(serialized)
    from hermes_cli.config import get_env_value

    if not get_env_value(_LITERAL_KEYS_ENV) and callable(getattr(keybox, "redact_json", None)):
        settings = load_convo_safe_settings()
        return keybox.redact_json(
            keybox.replay_session,
            serialized,
            redact_email=settings.redact_email,
            redact_long_ids=settings.redact_long_ids,
        )
    arguments = json.loads(serialized)
    safe = _project_value(keybox, arguments)
    return serialized if safe == arguments else json.dumps(safe)


def _project_calls(keybox, calls):
    if not isinstance(calls, list):
        return _project_value(keybox, calls)
    projected = []
    for call in calls:
        function = call.get("function") if isinstance(call, dict) else None
        if isinstance(function, dict) and isinstance(function.get("arguments"), str):
            serialized = function["arguments"]
            safe_args = _project_json_arguments(keybox, serialized)
            call = {**call, "function": {**function, "arguments": safe_args}}
        projected.append(call)
    return projected


def project_transcript_row(keybox, message: dict[str, Any], tool_calls: Any) -> tuple[dict[str, Any], Any]:
    """Project stored text without changing the occurrence or tool pairing IDs."""
    if keybox is None:
        return message, tool_calls
    try:
        projected = dict(message)
        for field in ("content", "api_content", "reasoning", "reasoning_content", "reasoning_details",
                      "codex_reasoning_items", "codex_message_items", "display_metadata"):
            if field in message:
                projected[field] = _project_value(keybox, message[field])
        return projected, _project_calls(keybox, tool_calls)
    except (ValueError, RuntimeError):
        raise ProtectedReplayError("Protected transcript could not be projected") from None


def write_user_message_content(db, session_id, row_id, content, display_metadata):
    """Rewrite the content of ONE known active user row. Used when a user turn was written at submit
    time (before the agent ran) and the turn prologue then rewrote the prompt it persists (@-file
    expansion, native image parts, a ``pre_llm_call`` veto's placeholder): the early row must show what
    the transcript will replay, not the raw keystrokes, and the turn must not append a second row for
    the same input. ``display_metadata``, when given, is merge-patched in (``None`` deletes; reactions survive)."""
    if not session_id or isinstance(row_id, bool) or not isinstance(row_id, int) or row_id <= 0:
        return 0
    from persistence.sqlite.conversation._store.messages import (
        _MERGE_DISPLAY_META, _encode_content, _encode_display_metadata,
    )

    holder = resolve_sqlite_holder(db)
    assert holder is not None  # unresolvable db: the old code raised AttributeError at holder._execute_write below

    def _do(conn):
        box = transcript_write_keybox(holder.db_path, conn, session_id)
        safe, _ = project_transcript_row(box, {"content": content, "display_metadata": display_metadata}, None)
        encoded = _encode_content(safe["content"])
        where = "WHERE id = ? AND session_id = ? AND role = 'user' AND active = 1"
        if display_metadata is None:
            return conn.execute(f"UPDATE messages SET content = ? {where}", (encoded, row_id, session_id)).rowcount
        return conn.execute(
            f"UPDATE messages SET content = ?, api_content = NULL, display_metadata = {_MERGE_DISPLAY_META} {where}",
            (encoded, _encode_display_metadata(safe["display_metadata"]), row_id, session_id),
        ).rowcount

    return holder._execute_write(_do)


def append_protected_pending_messages(db, session_id, receipt, messages):
    """Commit a sealed-spool replay receipt and its projected messages atomically."""
    from persistence.sqlite.conversation._store.messages import (
        _append_messages_in_transaction,
        _execute_transcript_write,
    )

    holder = resolve_sqlite_holder(db)
    assert holder is not None  # unresolvable db: the old code raised AttributeError on holder._TRANSCRIPT_WRITE_PATIENCE_S

    def write(conn):
        if conn.execute("SELECT 1 FROM state_meta WHERE key=?", (receipt,)).fetchone():
            return
        _append_messages_in_transaction(holder, conn, session_id, messages)
        conn.execute("INSERT INTO state_meta(key,value) VALUES (?,?)", (receipt, session_id))

    _execute_transcript_write(holder, write, messages, patience_s=holder._TRANSCRIPT_WRITE_PATIENCE_S)
