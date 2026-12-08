"""Offline ``hermes sessions maintain`` command: retention, dedupe, TTL, VACUUM INTO, rotation (#210)."""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

from hermes_cli.sessions_cmd import cmd_sessions
from persistence.sqlite._holder import StoreHolder
from persistence.sqlite.admin import SQLiteStoreAdmin
from persistence.sqlite.conversation._store.messages import append_message, get_messages
from persistence.sqlite.conversation._store.sessions import create_session, end_session, get_session
from persistence.sqlite.conversation._store.terminal import RESULT_PREFIX

NOW = 1_800_000_000.0
DAY = 86400.0


def _seed_bloated_db(tmp_path):
    (tmp_path / "config.yaml").write_text("sessions:\n  fts_trigram: true\n", encoding="utf-8")
    db_path = tmp_path / "state.db"
    holder = StoreHolder(db_path=db_path)
    try:
        create_session(holder, "old-ended", "cli")
        create_session(holder, "keep-recent", "cli")
        big_thought = "redundant chain of thought " * 200
        append_message(holder, "old-ended", "user", "old message " * 50)
        append_message(holder, "keep-recent", "assistant", "kept reply", reasoning_content=big_thought)
        end_session(holder, "old-ended", "user_exit")
        # Backdate old-ended session and inject legacy duplicate reasoning + orphaned admission results.
        holder._execute_write(
            lambda conn: (
                conn.execute(
                    "UPDATE sessions SET started_at = ?, ended_at = ? WHERE id = 'old-ended'",
                    (NOW - 120 * DAY, NOW - 100 * DAY),
                ),
                conn.execute(
                    "UPDATE messages SET timestamp = ? WHERE session_id = 'old-ended'",
                    (NOW - 100 * DAY,),
                ),
                conn.execute(
                    "UPDATE messages SET reasoning = reasoning_content, reasoning_details = ? "
                    "WHERE session_id = 'keep-recent'",
                    (json.dumps([{"type": "reasoning.text", "text": big_thought}]),),
                ),
                conn.executemany(
                    "INSERT INTO state_meta(key, value) VALUES (?, ?)",
                    [
                        (RESULT_PREFIX + f"orphan-{i}", json.dumps({"payload": "x" * 4096}))
                        for i in range(25)
                    ],
                ),
            )
        )
    finally:
        holder.close()
    return db_path


def test_maintain_dry_run_is_observational_and_live_compacts_with_rotation(tmp_path):
    db_path = _seed_bloated_db(tmp_path)
    # Pre-seed 3 old backups to verify rotation keeps only keep_backups=2 newest.
    for idx in range(3):
        bak = tmp_path / f"state.db.bak.2025010{idx}-000000"
        bak.write_bytes(b"old-backup")

    admin_ro = SQLiteStoreAdmin(db_path, read_only=True)
    probe = admin_ro.maintain_storage(dry_run=True, now=NOW)
    assert probe["dry_run"] is True
    assert probe["duplicate_reasoning_rows"] == 1
    assert probe["duplicate_reasoning_details_rows"] == 1
    assert probe["expired_admission_results"] == 25
    assert probe["has_trigram_fts"] is True

    admin = SQLiteStoreAdmin(db_path, read_only=False)
    res = admin.maintain_storage(
        drop_trigram=True,
        vacuum=True,
        keep_backups=2,
        dry_run=False,
        now=NOW,
    )
    assert res["vacuumed"] is True
    assert res["reasoning_cleared"] == 1
    assert res["reasoning_details_cleared"] == 1
    assert res["admission_results_pruned"] == 25
    assert res["trigram_dropped"] is True
    assert res["size_after"] < res["size_before"]
    assert len(res["backups_removed"]) == 2
    remaining_backups = list(tmp_path.glob("state.db.bak.*"))
    assert len(remaining_backups) == 2

    # Verify integrity and preserved canonical messages after atomic VACUUM INTO swap.
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'messages_fts_trigram'"
        ).fetchone() is None
    finally:
        conn.close()

    holder = StoreHolder(db_path=db_path)
    try:
        msgs = get_messages(holder, "keep-recent")
        assert len(msgs) == 1
        assert msgs[0]["content"] == "kept reply"
        assert msgs[0]["reasoning_content"].startswith("redundant chain of thought")
        assert msgs[0].get("reasoning") is None
    finally:
        holder.close()


def test_cli_sessions_maintain_end_to_end(tmp_path, monkeypatch, capsys):
    db_path = _seed_bloated_db(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    dry_args = SimpleNamespace(
        sessions_action="maintain",
        older_than_days=30.0,
        result_ttl_days=None,
        drop_trigram=True,
        no_vacuum=False,
        keep_backups=2,
        dry_run=True,
        yes=True,
        force=False,
    )
    assert cmd_sessions(dry_args) == 0
    out = capsys.readouterr().out
    assert "Dry run on" in out
    assert "sessions to prune:                1" in out

    live_args = SimpleNamespace(**{**dry_args.__dict__, "dry_run": False})
    assert cmd_sessions(live_args) == 0
    out = capsys.readouterr().out
    assert "sessions pruned:             1" in out
    assert "vacuumed (VACUUM INTO):      True" in out

    holder = StoreHolder(db_path=db_path)
    try:
        assert get_session(holder, "old-ended") is None
        assert get_session(holder, "keep-recent") is not None
    finally:
        holder.close()
