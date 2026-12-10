"""Default keyless one-way convo-safe redaction and OpenRouter guardrail canary (#209)."""

from __future__ import annotations

import json
import logging
import re
import sys
from types import ModuleType, SimpleNamespace

import pytest

from agent.protected_request import (
    project_complete_response,
    project_request,
    protected_tool_arguments,
    request_keybox,
)
from hermes_cli.config import atomic_config_write
from persistence.convo_safe_install import install_convo_safe_wheel
from persistence.protected_replay import (
    ProtectedReplayError,
    convo_safe_startup_status,
    log_convo_safe_startup_status,
)
from persistence.sqlite.conversation._store.messages import (
    append_message,
    get_messages,
    get_messages_as_conversation,
    get_resume_conversations,
)
from persistence.sqlite.conversation._store.sessions import create_session
from persistence_assembly import open_persistence, profile_scope


def _install_fake_convo_safe(monkeypatch) -> ModuleType:
    """Install a deterministic stub matching convo_safe 0.2.0's one-way JSON API."""
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    phone_re = re.compile(r"\+?\d[\d\-\s]{8,}\d")
    long_id_re = re.compile(r"\b\d{9,}\b")

    def redact_one_way(text: str, *, redact_email: bool = False, redact_long_ids: bool = False) -> str:
        out = text
        if redact_email:
            out = email_re.sub("[REDACTED:EMAIL]", out)
        out = phone_re.sub(lambda m: "[REDACTED:PHONE]" if "-" in m.group(0) or m.group(0).startswith("+") else m.group(0), out)
        if redact_long_ids:
            out = long_id_re.sub("[REDACTED:NUMERIC_ID]", out)
        return out

    def _walk_json(value, *, key: str | None = None, redact_email: bool, redact_long_ids: bool):
        if isinstance(value, str):
            if key == "version":
                return value
            return redact_one_way(value, redact_email=redact_email, redact_long_ids=redact_long_ids)
        if isinstance(value, int) and not isinstance(value, bool):
            if redact_long_ids and len(str(abs(value))) >= 9:
                return "[REDACTED:NUMERIC_ID]"
            return value
        if isinstance(value, list):
            return [_walk_json(v, redact_email=redact_email, redact_long_ids=redact_long_ids) for v in value]
        if isinstance(value, dict):
            return {
                k: _walk_json(v, key=k, redact_email=redact_email, redact_long_ids=redact_long_ids)
                for k, v in value.items()
            }
        return value

    def redact_json_one_way(raw_json: str, *, redact_email: bool = False, redact_long_ids: bool = False) -> str:
        parsed = json.loads(raw_json)
        safe = _walk_json(parsed, redact_email=redact_email, redact_long_ids=redact_long_ids)
        return json.dumps(safe, ensure_ascii=False)

    mod = ModuleType("convo_safe")
    mod.__version__ = "0.2.0"
    mod.redact_one_way = redact_one_way
    mod.redact_json_one_way = redact_json_one_way
    replay_mod = ModuleType("convo_safe.replay")
    replay_mod.open_bound_replay = lambda *a, **kw: None
    monkeypatch.setitem(sys.modules, "convo_safe", mod)
    monkeypatch.setitem(sys.modules, "convo_safe.replay", replay_mod)
    return mod


def test_default_one_way_guardrail_canary_preserves_valid_json_without_master_key(tmp_path, monkeypatch):
    """Canary: 10+ digit IDs, emails, and phones in tool_calls[*].function.arguments are
    redacted in default one-way mode with valid JSON preserved, version strings intact, and
    no master key or Keybox sidecar required."""
    _install_fake_convo_safe(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_CONVO_SAFE_MASTER_KEY", raising=False)
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda _name: None)

    raw_args = json.dumps({
        "run_id": 48046695434,
        "account_id": "1234567890123",
        "email": "canary-user@example.org",
        "phone": "+1-202-555-0100",
        "version": "2.2.3.3",
    })
    tool_calls = [{
        "id": "call_canary_1",
        "type": "function",
        "function": {"name": "dispatch_job", "arguments": raw_args},
    }]

    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "canary", "telegram")
        append_message(db, "canary", "user", content="Check run 48046695434 for canary-user@example.org (+1-202-555-0100)")
        append_message(db, "canary", "assistant", content="Running check", tool_calls=tool_calls)

        # Resume must never block when HERMES_CONVO_SAFE_MASTER_KEY is absent in default mode.
        history = get_messages_as_conversation(db, "canary")
        model_hist, _display_hist = get_resume_conversations(db, "canary")
        assert len(history) == 2
        assert len(model_hist) == 2
        assert not (tmp_path / "protected-transcripts").exists()

        # Persisted rows and replayed outbound request keep valid JSON with PII/IDs scrubbed.
        rows = get_messages(db, "canary")
        persisted_args = json.loads(rows[1]["tool_calls"][0]["function"]["arguments"])
        assert persisted_args["version"] == "2.2.3.3"
        assert persisted_args["email"] == "[REDACTED:EMAIL]"
        assert persisted_args["phone"] == "[REDACTED:PHONE]"
        assert persisted_args["run_id"] == "[REDACTED:NUMERIC_ID]"
        assert persisted_args["account_id"] == "[REDACTED:NUMERIC_ID]"

        # Outbound replay of historical plaintext rows also redacts cleanly without breaking JSON.
        agent = SimpleNamespace(persistence=store, _session_db=store, session_id="canary")
        projector = request_keybox(agent)
        assert projector is not None and getattr(projector, "is_one_way", False) is True
        outbound = project_request(projector, {
            "model": "anthropic/claude-sonnet-4",
            "messages": [
                {"role": "user", "content": "Legacy plaintext canary-user@example.org 987654321012"},
                {"role": "assistant", "content": None, "tool_calls": tool_calls},
            ],
        })
        replayed_args = json.loads(outbound["messages"][1]["tool_calls"][0]["function"]["arguments"])
        assert replayed_args["version"] == "2.2.3.3"
        assert "canary-user@example.org" not in json.dumps(outbound)
        assert "48046695434" not in json.dumps(outbound)
        assert "+1-202-555-0100" not in json.dumps(outbound)

        # Tool dispatch and complete response handling never block on local restoration in one-way mode.
        safe_args, needs_restore = protected_tool_arguments(agent, {"email": "canary-user@example.org", "version": "2.2.3.3"})
        assert needs_restore is False
        assert safe_args == {"email": "[REDACTED:EMAIL]", "version": "2.2.3.3"}

        reply = SimpleNamespace(
            content="Sent to canary-user@example.org",
            reasoning=None,
            provider_data=None,
            tool_calls=[SimpleNamespace(function=SimpleNamespace(arguments=raw_args))],
        )
        project_complete_response(projector, reply)
        assert reply.content == "Sent to [REDACTED:EMAIL]"
        assert json.loads(reply.tool_calls[0].function.arguments)["version"] == "2.2.3.3"


def test_startup_self_check_logs_active_mode_for_one_way_keybox_and_off(tmp_path, monkeypatch, caplog):
    _install_fake_convo_safe(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda _name: None)

    with caplog.at_level(logging.INFO, logger="persistence.protected_replay"):
        status = log_convo_safe_startup_status("default")
    assert status.active_mode == "one_way"
    assert status.warning is None
    assert "mode=one_way" in caplog.text

    atomic_config_write(tmp_path / "config.yaml", {"convo_safe": {"mode": "keybox"}})
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="persistence.protected_replay"):
        kb_status = log_convo_safe_startup_status("secure")
    assert kb_status.active_mode == "keybox_missing_key"
    assert kb_status.warning and "HERMES_CONVO_SAFE_MASTER_KEY" in kb_status.warning
    assert "keybox_missing_key" in caplog.text

    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda name: "aa" * 32 if name == "HERMES_CONVO_SAFE_MASTER_KEY" else None)
    assert convo_safe_startup_status().active_mode == "keybox"

    atomic_config_write(tmp_path / "config.yaml", {"convo_safe": {"mode": "off"}})
    assert convo_safe_startup_status().active_mode == "off"


def test_keybox_opt_in_fails_closed_without_key_when_explicitly_enabled(tmp_path, monkeypatch):
    from persistence.protected_replay import require_plaintext_fallback_allowed

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda _name: None)

    # Default one_way mode with missing key never blocks plaintext fallback.
    require_plaintext_fallback_allowed(tmp_path / "state.db", "sess-1")

    # Explicit keybox opt-in fails closed when no binding is present.
    atomic_config_write(tmp_path / "config.yaml", {"convo_safe": {"mode": "keybox"}})
    with pytest.raises(ProtectedReplayError, match="requires a verified fallback"):
        require_plaintext_fallback_allowed(tmp_path / "state.db", "sess-1")


def test_install_convo_safe_wheel_rejects_missing_local_file(tmp_path):
    missing = tmp_path / "convo_safe-0.2.0-missing.whl"
    result = install_convo_safe_wheel(str(missing))
    assert result.ok is False
    assert result.error and "wheel file not found" in result.error


def test_install_convo_safe_targets_active_pm_environment_python(tmp_path, monkeypatch):
    """When Hermes runs with a PM-selected venv on sys.path, install/probe must target that venv's python."""
    pm_python = tmp_path / "pm-venv" / "bin" / "python"
    pm_python.parent.mkdir(parents=True)
    pm_python.write_text("", encoding="utf-8")

    monkeypatch.setattr("pm.environments.running_from_selected_environment", lambda _root: True)
    monkeypatch.setattr("pm.environments.project_python", lambda _root: pm_python)

    probed: list[str] = []

    def fake_probe(python_executable=None):
        probed.append(python_executable or "")
        return {
            "installed": True,
            "has_one_way": True,
            "has_keybox_replay": True,
            "version": "0.2.0",
        }

    monkeypatch.setattr("persistence.convo_safe_install.probe_convo_safe", fake_probe)
    result = install_convo_safe_wheel(check_only=True)
    assert result.ok is True
    assert result.python == str(pm_python)
    assert probed == [str(pm_python)]


def test_startup_self_check_can_route_logs_to_gateway_logger(tmp_path, monkeypatch, caplog):
    """Passing target_logger emits the active convo-safe mode onto gateway.run so gateway.log records it (#237)."""
    _install_fake_convo_safe(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda _name: None)

    gateway_logger = logging.getLogger("gateway.run")
    with caplog.at_level(logging.INFO, logger="gateway.run"):
        status = log_convo_safe_startup_status(target_logger=gateway_logger)
    assert status.active_mode == "one_way"
    assert any(
        rec.name == "gateway.run" and "convo-safe protection active: mode=one_way" in rec.getMessage()
        for rec in caplog.records
    )


def test_uv_install_command_ignores_repo_exclude_newer_config(monkeypatch):
    """Explicit install-convo-safe via uv passes --no-config so repo exclude-newer does not hide fresh releases (#237)."""
    from persistence.convo_safe_install import _install_command

    monkeypatch.setattr("persistence.convo_safe_install.shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    cmd = _install_command("/opt/venv/bin/python", "convo-safe>=0.2.0")
    assert cmd[:4] == ["/usr/bin/uv", "pip", "install", "--no-config"]
    assert "--refresh-package" in cmd and "convo-safe" in cmd
    assert cmd[-3:] == ["--python", "/opt/venv/bin/python", "convo-safe>=0.2.0"]


def test_startup_self_check_succeeds_under_multiplex_without_bound_secret_scope(tmp_path, monkeypatch, caplog):
    """Under a multiplexed gateway boot probe (no active per-turn secret scope), startup status
    must log mode=one_way (and keybox via profile .env) without raising UnscopedSecretError (#237)."""
    from agent import secret_scope

    _install_fake_convo_safe(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    token = secret_scope.set_multiplex_context(True)
    try:
        gateway_logger = logging.getLogger("gateway.run")
        with caplog.at_level(logging.INFO, logger="gateway.run"):
            status = log_convo_safe_startup_status(target_logger=gateway_logger)
        assert status.active_mode == "one_way"
        assert any(
            rec.name == "gateway.run" and "convo-safe protection active: mode=one_way" in rec.getMessage()
            for rec in caplog.records
        )

        # Opt-in keybox mode also reads the profile's .env cleanly under multiplex boot.
        atomic_config_write(tmp_path / "config.yaml", {"convo_safe": {"mode": "keybox"}})
        (tmp_path / ".env").write_text(f"HERMES_CONVO_SAFE_MASTER_KEY={'ab' * 32}\n", encoding="utf-8")
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="gateway.run"):
            kb_status = log_convo_safe_startup_status(target_logger=gateway_logger)
        assert kb_status.active_mode == "keybox"
        assert kb_status.master_key_configured is True
    finally:
        secret_scope.reset_multiplex_context(token)
