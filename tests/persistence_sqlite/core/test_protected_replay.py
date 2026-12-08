"""Protected model history must reopen its exact sidecar before returning rows."""

from pathlib import Path

import pytest

import persistence.protected_replay
from persistence.protected_replay import ProtectedReplayError, replay_log_path, resolve_store_db_path
from persistence.protected_replay_init import create_protected_session
from persistence.sqlite.conversation._store.compression import publish_compression_child
from persistence.sqlite.conversation._store.messages import (
    append_message,
    append_messages_batch,
    get_messages,
    get_messages_as_conversation,
    get_resume_conversations,
    set_user_message_content,
)
from persistence.sqlite.conversation._store.sessions import (
    create_session,
    get_session,
    get_session_model_config_value,
    patch_session_model_config,
    update_system_prompt,
)
from persistence_assembly import open_persistence, profile_scope


def test_bound_history_validates_before_returning_without_rewriting(tmp_path, monkeypatch):
    marker = "[[CONVO_SAFE:v1:{synthetic}]]"
    binding = {"scope": 1, "lineage": "fixture", "sidecar": "fixture"}
    calls = []

    def verify(path, session_id, saved_binding, messages):
        calls.append((path, session_id, saved_binding, messages))

    monkeypatch.setattr(persistence.protected_replay, "verify_protected_replay", verify)
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "saved", "test")
        append_message(db, "saved", "user", content=marker)
        assert get_messages_as_conversation(db, "saved")[0]["content"] == marker
        assert calls == []
        patch_session_model_config(db, "saved", {"replay_binding": binding})
        result = get_messages_as_conversation(db, "saved")
        assert calls == [(db.db_path, "saved", binding, result)]
        assert result[0]["content"] == marker


def test_missing_key_stops_model_history_but_keeps_analytics(tmp_path, monkeypatch):
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda _name: None)
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "saved", "test")
        append_message(db, "saved", "user", content="redacted fixture")
        patch_session_model_config(db, "saved", {"replay_binding": {"scope": 1}})
        with pytest.raises(ProtectedReplayError, match="could not be verified"):
            get_messages_as_conversation(db, "saved")
        with pytest.raises(ProtectedReplayError, match="could not be verified"):
            get_resume_conversations(db, "saved")
        assert get_messages_as_conversation(db, "saved", include_compacted=True)[0]["content"] == "redacted fixture"


def test_sidecar_location_is_profile_local_even_for_path_like_session_ids():
    root = Path("/example/profile")
    log = replay_log_path(root / "state.db", "../../foreign/session")
    assert log.parent == root / "protected-transcripts"
    assert log.suffix == ".jsonl"


def test_unbound_child_cannot_replay_protected_ancestor(tmp_path):
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "parent", "test")
        append_message(db, "parent", "user", content="protected fixture")
        patch_session_model_config(db, "parent", {"replay_binding": {"scope": 1}})
        publish_compression_child(
            db,
            parent_session_id="parent",
            child_session_id="child",
            source="test",
            messages=[{"role": "user", "content": "summary"}],
            require_compression_lease=False,
        )
        with pytest.raises(ProtectedReplayError, match="lineage has no replay binding"):
            get_messages_as_conversation(db, "child", include_ancestors=True)


def test_protected_sqlite_writes_project_and_keep_tool_pairing(tmp_path, monkeypatch):
    class Projector:
        replay_session = 1

        def redact_model_text(self, scope, value, *, redact_email):
            assert scope == self.replay_session and redact_email
            return value.replace("fixture@example.org", "[email-marker]")

    monkeypatch.setattr(persistence.protected_replay, "_open_sidecar", lambda *args, **kwargs: Projector())
    monkeypatch.setattr("persistence.protected_replay_fallback.remember_fallback_binding", lambda *_: None)
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "saved", "test")
        patch_session_model_config(db, "saved", {"replay_binding": {"scope": 1}})
        row_id = append_message(db, "saved", "user", content="fixture@example.org")
        assert set_user_message_content(db, "saved", row_id, "Updated fixture@example.org") == 1
        append_messages_batch(db, "saved", [
            {"role": "assistant", "tool_calls": [{
                "id": "call-id", "function": {"name": "mail", "arguments": '{"to": "fixture@example.org"}'},
            }]},
            {"role": "tool", "tool_call_id": "call-id", "content": "fixture@example.org"},
        ])
        rows = get_messages(db, "saved")
        assert rows[0]["content"] == "Updated [email-marker]"
        assert rows[1]["tool_calls"][0]["id"] == rows[2]["tool_call_id"] == "call-id"
        assert "[email-marker]" in rows[1]["tool_calls"][0]["function"]["arguments"]
        assert rows[2]["content"] == "[email-marker]"


def test_unavailable_sidecar_prevents_protected_write(tmp_path, monkeypatch):
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda _name: None)
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "saved", "test")
        patch_session_model_config(db, "saved", {"replay_binding": {"scope": 1}})
        with pytest.raises(ProtectedReplayError):
            append_message(db, "saved", "user", content="private fixture")
        assert get_messages(db, "saved") == []


@pytest.mark.parametrize("key_configured", [True, False])
def test_protected_transcript_fallbacks_do_not_write_plaintext(tmp_path, monkeypatch, key_configured):
    from gateway.shutdown_flush import spool_dropped_transcript_message
    from session_rescue import divert_session_transcript_jsonl

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda _name: "fixture" if key_configured else None)
    if not key_configured:
        log = replay_log_path(tmp_path / "state.db", "saved")
        log.parent.mkdir()
        log.with_name(log.name + ".keybox.sqlite").touch()

    record = {"role": "user", "content": "private fixture"}
    with pytest.raises(ProtectedReplayError, match="requires a verified fallback"):
        divert_session_transcript_jsonl("saved", [record], sessions_dir=tmp_path / "sessions")
    assert spool_dropped_transcript_message("saved", record) is None
    assert not (tmp_path / "sessions").exists()
    assert not (tmp_path / "pending_messages").exists()


def test_signed_binding_keeps_fallbacks_redacted_without_sqlite(tmp_path, monkeypatch):
    import json

    from gateway.shutdown_flush import spool_dropped_transcript_message
    from persistence.protected_replay_fallback import remember_fallback_binding
    from session_rescue import divert_session_transcript_jsonl

    class Projector:
        replay_session = 1

        def redact_model_text(self, _scope, value, *, redact_email):
            assert redact_email
            return value.replace("fixture@example.org", "[email-marker]")

    path = tmp_path / "state.db"
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr("persistence.protected_replay_fallback._master_key", lambda: bytes(32))
    binding = {"scope": 1, "lineage": "fixture-lineage", "sidecar": "fixture-sidecar"}

    def open_bound(db_path, session_id, expected, *, writable):
        assert (db_path, session_id, expected, writable) == (path, "saved", binding, True)
        return Projector()

    monkeypatch.setattr("persistence.protected_replay_fallback._open_sidecar", open_bound)
    log = replay_log_path(path, "saved")
    log.parent.mkdir()
    remember_fallback_binding(path, "saved", binding)

    record = {"role": "user", "content": "Message fixture@example.org"}
    assert divert_session_transcript_jsonl("saved", [record], sessions_dir=tmp_path / "sessions") == log
    assert json.loads(log.read_text())["content"] == "Message [email-marker]"
    spool = spool_dropped_transcript_message("saved", record)
    assert json.loads(spool.read_text())["data"]["message"]["content"] == "Message [email-marker]"
    assert not path.exists()
    assert record["content"] == "Message fixture@example.org"

    manifest = log.with_suffix(".binding.json")
    envelope = json.loads(manifest.read_text())
    envelope["binding"]["sidecar"] = "wrong"
    manifest.write_text(json.dumps(envelope))
    with pytest.raises(ProtectedReplayError, match="could not be verified"):
        divert_session_transcript_jsonl("saved", [record], sessions_dir=tmp_path / "sessions")
    assert len(log.read_text().splitlines()) == 1


def test_initialize_protected_session_commits_binding_and_projects_system_prompt(tmp_path, monkeypatch):
    binding = {"scope": 2, "lineage": "fixture-lineage", "sidecar": "fixture-sidecar"}

    class Projector:
        replay_session = 2

        def redact_model_text(self, _scope, value, *, redact_email):
            assert redact_email
            return value.replace("fixture@example.org", "[email-marker]")

    monkeypatch.setattr("persistence.protected_replay_init._prepare_sidecar", lambda *_: (binding, Projector()))
    monkeypatch.setattr("persistence.protected_replay_init._open_sidecar", lambda *_, **__: Projector())
    monkeypatch.setattr("persistence.protected_replay_init.remember_fallback_binding", lambda *_: None)
    monkeypatch.setattr("persistence.protected_replay._open_sidecar", lambda *_, **__: Projector())
    monkeypatch.setattr("persistence.protected_replay_fallback.remember_fallback_binding", lambda *_: None)
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        assert create_protected_session(db, "new", "test", system_prompt="Contact fixture@example.org.") == "new"
        assert get_session_model_config_value(db, "new", "replay_binding") == binding
        assert get_session(db, "new")["system_prompt"] == "Contact [email-marker]."
        update_system_prompt(db, "new", "Updated fixture@example.org.")
        assert get_session(db, "new")["system_prompt"] == "Updated [email-marker]."
        assert create_protected_session(db, "new", "test") == "new"
        create_session(db, "existing", "test")
        with pytest.raises(ProtectedReplayError, match="Existing session"):
            create_protected_session(db, "existing", "test")


@pytest.mark.parametrize("persisted_file", ["sidecar", "binding"])
def test_lost_binding_cannot_downgrade_reads_writes_or_requests(tmp_path, persisted_file):
    from agent.protected_request import session_request_keybox

    path = tmp_path / "state.db"
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "saved", "test")
        append_message(db, "saved", "user", content="redacted fixture")
        log = replay_log_path(path, "saved")
        log.parent.mkdir()
        if persisted_file == "sidecar":
            log.with_name(log.name + ".keybox.sqlite").touch()
        else:
            log.with_suffix(".binding.json").touch()
        with pytest.raises(ProtectedReplayError, match="missing its saved replay binding"):
            get_messages_as_conversation(db, "saved")
        with pytest.raises(ProtectedReplayError, match="missing its saved replay binding"):
            append_message(db, "saved", "user", content="must stay off disk")
        with pytest.raises(ProtectedReplayError, match="missing its saved replay binding"):
            session_request_keybox(db, "saved")
        assert [row["content"] for row in get_messages(db, "saved")] == ["redacted fixture"]


def test_sessions_command_initializes_protected_store(tmp_path, monkeypatch, capsys):
    import argparse

    from hermes_cli.subcommands.sessions import build_sessions_parser, cmd_sessions_lazy

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    calls = []
    monkeypatch.setattr(
        "persistence.protected_replay_init.create_protected_session",
        lambda db, sid, source: calls.append((resolve_store_db_path(db), sid, source)),
    )
    parser = argparse.ArgumentParser()
    build_sessions_parser(parser.add_subparsers(), cmd_sessions=cmd_sessions_lazy)
    args = parser.parse_args(["sessions", "create-protected"])
    assert args.func(args) == 0
    session_id = capsys.readouterr().out.strip()
    assert session_id
    assert calls == [(tmp_path / "state.db", session_id, "cli")]
