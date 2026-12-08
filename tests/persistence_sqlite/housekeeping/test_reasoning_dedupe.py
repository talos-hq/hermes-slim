"""Deduplicating reasoning columns prevents 3x storage bloat without losing provider metadata (#210)."""

from __future__ import annotations

import json

from persistence.sqlite.conversation._store.messages import append_message, get_messages, get_messages_as_conversation
from persistence.sqlite.conversation._store.sessions import create_session
from persistence.sqlite.housekeeping._bloat import (
    REASONING_DEDUPE_MIGRATION_KEY,
    deduplicate_reasoning_rows,
    run_reasoning_dedupe_migration_once,
)
from persistence_assembly import open_persistence, profile_scope


def test_append_message_deduplicates_identical_reasoning_and_preserves_signed_details(tmp_path):
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "s1", "telegram")

        # Identical reasoning + reasoning_content + plain text-only reasoning_details -> stored once.
        append_message(
            db,
            "s1",
            "assistant",
            content="answer",
            reasoning="chain of thought",
            reasoning_content="chain of thought",
            reasoning_details=[{"type": "reasoning.text", "text": "chain of thought"}],
        )
        # Signed reasoning_details MUST be preserved verbatim for provider replay.
        signed_details = [{"type": "reasoning.text", "text": "signed thought", "signature": "sig-abc123"}]
        append_message(
            db,
            "s1",
            "assistant",
            content="signed answer",
            reasoning="signed thought",
            reasoning_content="signed thought",
            reasoning_details=signed_details,
        )
        # Distinct reasoning vs reasoning_content are both preserved.
        append_message(
            db,
            "s1",
            "assistant",
            content="distinct answer",
            reasoning="summary reasoning",
            reasoning_content="full raw reasoning",
        )

        with db._read_ctx() as conn:
            raw = conn.execute(
                "SELECT reasoning, reasoning_content, reasoning_details FROM messages WHERE session_id = 's1' ORDER BY id"
            ).fetchall()

        assert raw[0]["reasoning"] is None
        assert raw[0]["reasoning_content"] == "chain of thought"
        assert raw[0]["reasoning_details"] is None

        assert raw[1]["reasoning"] is None
        assert raw[1]["reasoning_content"] == "signed thought"
        assert json.loads(raw[1]["reasoning_details"]) == signed_details

        assert raw[2]["reasoning"] == "summary reasoning"
        assert raw[2]["reasoning_content"] == "full raw reasoning"

        convo = get_messages_as_conversation(db, "s1")
        assert convo[0]["reasoning_content"] == "chain of thought"
        assert convo[1]["reasoning_details"] == signed_details
        assert convo[2]["reasoning"] == "summary reasoning"
        assert convo[2]["reasoning_content"] == "full raw reasoning"
        assert len(get_messages(db, "s1")) == 3


def test_reasoning_dedupe_migration_nulls_legacy_redundant_copies_idempotently(tmp_path):
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        db = store._bound_store().holder()
        create_session(db, "legacy", "telegram")

        # Simulate pre-fix bloated rows written directly to SQLite.
        signed_json = json.dumps([{"type": "reasoning.text", "text": "signed", "signature": "s1"}])
        plain_dup_json = json.dumps([{"type": "reasoning.text", "text": "dup thought"}])

        def seed(conn):
            conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp, reasoning, reasoning_content, reasoning_details) "
                "VALUES ('legacy', 'assistant', 'ok1', 100.0, 'dup thought', 'dup thought', ?)",
                (plain_dup_json,),
            )
            conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp, reasoning, reasoning_content, reasoning_details) "
                "VALUES ('legacy', 'assistant', 'ok2', 101.0, 'signed', 'signed', ?)",
                (signed_json,),
            )
            conn.execute("DELETE FROM state_meta WHERE key = ?", (REASONING_DEDUPE_MIGRATION_KEY,))

        db._execute_write(seed)

        first = db._execute_write(run_reasoning_dedupe_migration_once)
        assert first == {"reasoning_cleared": 2, "reasoning_details_cleared": 1}

        # Second invocation is a no-op (idempotent via state_meta marker).
        second = db._execute_write(run_reasoning_dedupe_migration_once)
        assert second == {"reasoning_cleared": 0, "reasoning_details_cleared": 0}
        assert db._execute_write(deduplicate_reasoning_rows) == {"reasoning_cleared": 0, "reasoning_details_cleared": 0}

        with db._read_ctx() as conn:
            rows = conn.execute(
                "SELECT reasoning, reasoning_content, reasoning_details FROM messages WHERE session_id = 'legacy' ORDER BY id"
            ).fetchall()
        assert rows[0]["reasoning"] is None and rows[0]["reasoning_content"] == "dup thought" and rows[0]["reasoning_details"] is None
        assert rows[1]["reasoning"] is None and rows[1]["reasoning_content"] == "signed" and rows[1]["reasoning_details"] == signed_json
