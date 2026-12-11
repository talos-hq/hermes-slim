"""The runtime ledger keeps protected input and outcome text redacted."""

import json

import pytest

from gateway.session_ingress_media import ingress_fingerprint, reconcile_native_retry
from gateway.session_results import admission_result
from persistence.protected_replay import ProtectedReplayError
from persistence.protected_replay_init import create_protected_session
from persistence.core.errors import AuthorityRefusal
from persistence.sqlite.authority import _admission_store as runtime
from persistence.sqlite.authority._runtime_ends import begin_runtime_epoch
from persistence.sqlite.conversation._store.messages import append_message, get_messages_as_conversation
from persistence.sqlite.conversation._store.sessions import create_session
from persistence_assembly import open_persistence, profile_scope


def test_protected_ledger_projects_text_and_keeps_retry_identity(tmp_path, monkeypatch):
    pytest.importorskip("convo_safe.replay")
    monkeypatch.setenv("HERMES_CONVO_SAFE_MASTER_KEY", "00" * 32)
    db_path = tmp_path / "state.db"
    email = "queue-fixture@example.org"

    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_protected_session(db, "fixture", "cli")
        epoch = begin_runtime_epoch(db, instance_id="fixture")
        identity = dict(epoch=epoch, principal_id="fixture", session_id="fixture", request_id="once")
        native = {"text": email}
        payload = {"text": email, "native_text_v1": native}
        native["ingress_sha256"] = ingress_fingerprint(payload)
        first, _ = runtime.admit_session_input(db, **identity, payload=payload)
        assert email not in json.dumps(first)
        assert "[[CONVO_SAFE:" in first["payload"]["text"]
        assert first["payload"]["text"] == first["payload"]["native_text_v1"]["text"]
        assert runtime.admit_session_input(db, **identity, payload=payload)[0] == first
        retry = reconcile_native_retry(
            store, principal_id="fixture", session_id="fixture", request_id="once", payload=payload,
        )
        assert retry == first["payload"]
        assert runtime.admit_session_input(db, **identity, payload=retry)[0] == first
        with pytest.raises(AuthorityRefusal, match="admission_conflict"):
            runtime.admit_session_input(db, **identity, payload=first["payload"], intent="steer")
        with pytest.raises(AuthorityRefusal, match="admission_conflict"):
            runtime.admit_session_input(db, **identity, payload={"text": "changed"})
        claimed = runtime.claim_session_input(db, epoch=epoch, session_id="fixture")
        error = "provider-fixture@example.org"
        runtime.settle_session_input(
            db, epoch=epoch, admission_id=claimed["admission_id"], generation=claimed["generation"],
            outcome="failed", result={"result": {"error": error}},
        )
        stored = admission_result(store, claimed["admission_id"])
        assert "[[CONVO_SAFE:" in stored["result"]["error"]
        assert error not in json.dumps(stored)

    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        saved = runtime.get_session_admission(db, admission_id=first["admission_id"])
        assert saved["payload"] == first["payload"]
    assert email.encode() not in db_path.read_bytes()
    assert error.encode() not in db_path.read_bytes()


def test_protected_rehome_requires_a_destination_with_the_queued_mappings(tmp_path, monkeypatch):
    pytest.importorskip("convo_safe.replay")
    from agent.protected_request import protected_child_config, session_request_keybox

    monkeypatch.setenv("HERMES_CONVO_SAFE_MASTER_KEY", "00" * 32)
    email = "move-fixture@example.org"
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_protected_session(db, "source", "test")
        create_session(db, "plain", "test")
        epoch = begin_runtime_epoch(db, instance_id="fixture")
        identity = dict(epoch=epoch, principal_id="messaging:fixture", request_id="once")
        payload = {"text": email}
        queued, _ = runtime.admit_session_input(db, **identity, session_id="source", payload=payload)
        move = dict(epoch=epoch, old_session_id="source", principal_prefix="messaging:")
        with pytest.raises(ProtectedReplayError):
            runtime.rehome_queued_inputs(db, **move, new_session_id="plain")
        assert runtime.get_session_admission(db, admission_id=queued["admission_id"]) == queued

        config = protected_child_config(db, "source", "next", {})
        create_session(db, "next", "test", model_config=config)
        assert runtime.rehome_queued_inputs(db, **move, new_session_id="next") == [queued["admission_id"]]
        moved, _ = runtime.admit_session_input(db, **identity, session_id="next", payload=payload)
        assert moved["admission_id"] == queued["admission_id"]
        assert moved["payload"] == queued["payload"]
        box = session_request_keybox(db, "next")
        assert box.restore_strict(box.replay_session, moved["payload"]["text"], 1024) == email


def test_configured_literal_survives_projection_and_exact_restore(tmp_path, monkeypatch):
    pytest.importorskip("convo_safe.replay")
    from agent.protected_request import project_request, session_request_keybox

    monkeypatch.setenv("HERMES_CONVO_SAFE_MASTER_KEY", "00" * 32)
    monkeypatch.setenv("HERMES_CONVO_SAFE_LITERAL_KEYS", "FIXTURE_TOKEN, FIXTURE_PREFIX")
    token = "opaque fixture suffix@example.org"
    monkeypatch.setenv("FIXTURE_TOKEN", token)
    monkeypatch.setenv("FIXTURE_PREFIX", "opaque fixture")
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_protected_session(db, "fixture", "test")
        box = session_request_keybox(db, "fixture")
        request = {"messages": [{"role": "user", "content": f"Use {token}."}]}
        safe = project_request(box, request)
        content = safe["messages"][0]["content"]
        assert token not in content and "suffix@example.org" not in content
        assert content.count("[[CONVO_SAFE:") == 1
        assert project_request(box, safe) == safe
        assert box.restore_strict(box.replay_session, content, 1024) == f"Use {token}."
        append_message(db, "fixture", "user", content=request["messages"][0]["content"])
        assert get_messages_as_conversation(db, "fixture")[-1]["content"] == content
        args = {"nested": {token: token}}
        tool_request = {"messages": [{"role": "assistant", "tool_calls": [
            {"id": "call-fixture", "function": {"name": "lookup", "arguments": json.dumps(args)}}
        ]}]}
        safe_call = project_request(box, tool_request)["messages"][0]["tool_calls"][0]
        assert safe_call["id"] == "call-fixture" and safe_call["function"]["name"] == "lookup"
        safe_args = json.loads(safe_call["function"]["arguments"])
        (safe_key,) = safe_args["nested"]
        assert safe_key == safe_args["nested"][safe_key]
        assert box.restore_strict(box.replay_session, safe_key, 1024) == token
        append_message(db, "fixture", "assistant", tool_calls=tool_request["messages"][0]["tool_calls"])
        history = get_messages_as_conversation(db, "fixture")
        assert history[-1]["tool_calls"][0]["function"]["arguments"] == safe_call["function"]["arguments"]
        tool_request["messages"][0]["tool_calls"][0]["id"] = token
        with pytest.raises(ProtectedReplayError, match="protocol identifier"):
            project_request(box, tool_request)


def test_one_way_admission_preserves_native_routing_and_auth_ids(tmp_path, monkeypatch):
    """Default one-way convo-safe mode must redact user-authored text without
    corrupting numeric user/chat IDs, route keys, provenance, or media paths in
    ``native_text_v1`` (otherwise Telegram/Discord re-authorization fails with
    ``permission_denied (user_not_authorized)`` and pauses every conversation)."""
    pytest.importorskip("convo_safe")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_CONVO_SAFE_MASTER_KEY", raising=False)
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda _name: None)

    uid = "887113368"
    route = f"agent:hermeszach3:telegram:dm:{uid}"
    media_path = f"/tmp/hermes/{uid}/123456789012/photo.jpg"
    sha = "1234567890" + "a" * 54
    email = "user-pii@example.org"
    payload = {
        "text": f"hi from {email} ref 9876543210",
        "native_text_v1": {
            "source": {
                "platform": "telegram",
                "chat_id": uid,
                "user_id": uid,
                "chat_name": "Zach",
                "user_name": "Zach",
                "chat_type": "dm",
                "is_bot": False,
                "message_id": "690",
                "profile": "hermeszach3",
                "thread_id": None,
            },
            "route": route,
            "provenance": {
                "connector": "1234567890abcdef",
                "platform": "telegram",
                "runtime_home": str(tmp_path),
                "transport_home": str(tmp_path),
                "transport_profile": "hermeszach3",
            },
            "timestamp": "2026-12-11T12:12:45+00:00",
            "media": [{"path": media_path, "sha256": sha, "size": 42}],
            "event": {
                "user_id": uid,
                "user_name": "Zach",
                "message_id": "690",
                "platform_update_id": 364516846,
                "reply_to_message_id": "671",
                "reply_to_text": f"quoted {email}",
                "reply_to_author_id": uid,
                "reply_to_author_name": "Zach",
                "reply_to_is_own_message": False,
                "allow_gateway_control": True,
                "reply_expected": True,
            },
        },
    }
    payload["native_text_v1"]["ingress_sha256"] = ingress_fingerprint(payload)

    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "tg-sess", "telegram")
        create_session(db, "tg-next", "telegram")
        epoch = begin_runtime_epoch(db, instance_id="tg-fixture")
        identity = dict(
            epoch=epoch,
            principal_id=f'messaging:["hermeszach3","telegram","{uid}",null,"{uid}"]',
            session_id="tg-sess",
            request_id="690",
        )
        admitted, created = runtime.admit_session_input(db, **identity, payload=payload)
        assert created is True

        stored = admitted["payload"]
        # User-authored text is still redacted in one-way mode.
        assert email not in stored["text"]
        assert "9876543210" not in stored["text"]
        assert email not in stored["native_text_v1"]["event"]["reply_to_text"]

        # Structural routing, auth, provenance, media, and digest fields survive verbatim.
        env = stored["native_text_v1"]
        assert env["source"]["user_id"] == uid
        assert env["source"]["chat_id"] == uid
        assert env["event"]["user_id"] == uid
        assert env["event"]["reply_to_author_id"] == uid
        assert env["route"] == route
        assert env["provenance"]["connector"] == "1234567890abcdef"
        assert env["media"] == [{"path": media_path, "sha256": sha, "size": 42}]
        assert env["ingress_sha256"] == payload["native_text_v1"]["ingress_sha256"]

        # Exact retry reconciliation continues to match the admitted row.
        assert runtime.admit_session_input(db, **identity, payload=payload)[0] == admitted

        # Rehoming queued inputs onto a new session preserves structural fields too.
        moved_ids = runtime.rehome_queued_inputs(
            db, epoch=epoch, old_session_id="tg-sess", new_session_id="tg-next", principal_prefix="messaging:"
        )
        assert moved_ids == [admitted["admission_id"]]
        moved = runtime.get_session_admission(db, admission_id=admitted["admission_id"])
        assert moved["payload"]["native_text_v1"]["source"]["user_id"] == uid
        assert moved["payload"]["native_text_v1"]["route"] == route


def test_one_way_admission_preserves_local_automation_and_attachments(tmp_path, monkeypatch):
    """One-way redaction must preserve structural IDs in ``local_automation_v1``
    and file references in ``attachments_v1`` while redacting prompt text."""
    pytest.importorskip("convo_safe")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_CONVO_SAFE_MASTER_KEY", raising=False)
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda _name: None)

    target_id = "20261211041241999"
    attachment_path = "/tmp/cache/123456789012/img.png"
    attachment_sha = "9876543210" + "b" * 54
    payload = {
        "text": "notify admin@example.org",
        "local_automation_v1": {"owner": "owner-123456789", "target": target_id},
        "attachments_v1": {
            "media": [{"path": attachment_path, "sha256": attachment_sha, "size": 10}],
            "media_types": ["image/png"],
        },
    }
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "owner-123456789", "local")
        create_session(db, target_id, "local")
        epoch = begin_runtime_epoch(db, instance_id="auto-fixture")
        admitted, _ = runtime.admit_session_input(
            db,
            epoch=epoch,
            principal_id="automation:test",
            session_id="owner-123456789",
            request_id="auto-1",
            payload=payload,
        )
        stored = admitted["payload"]
        assert "admin@example.org" not in stored["text"]
        assert stored["local_automation_v1"] == payload["local_automation_v1"]
        assert stored["attachments_v1"] == payload["attachments_v1"]
