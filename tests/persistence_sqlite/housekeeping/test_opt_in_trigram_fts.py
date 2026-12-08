"""Opt-in secondary trigram FTS index (``sessions.fts_trigram``) (#210)."""

from __future__ import annotations

from persistence.sqlite._holder import StoreHolder
from persistence.sqlite.conversation._store.messages import append_message
from persistence.sqlite.conversation._store.search import search_messages
from persistence.sqlite.conversation._store.sessions import create_session
from persistence.sqlite.housekeeping._bloat import drop_trigram_fts, enable_trigram_fts


def _fts_tables(holder: StoreHolder) -> set[str]:
    with holder._read_ctx() as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('messages_fts', 'messages_fts_trigram')"
        ).fetchall()
    return {row[0] for row in rows}


def test_fresh_db_creates_single_fts_index_and_cjk_falls_back_to_like(tmp_path):
    holder = StoreHolder(db_path=tmp_path / "state.db")
    try:
        assert _fts_tables(holder) == {"messages_fts"}
        assert holder._fts_enabled is True
        assert holder._trigram_available is False

        create_session(holder, "s1", "cli")
        append_message(holder, "s1", "user", "hello world and 页面打不开 error")

        ascii_hits = search_messages(holder, "hello")
        assert any("hello" in (hit.get("snippet") or "") and hit.get("session_id") == "s1" for hit in ascii_hits)
        cjk_hits = search_messages(holder, "页面打不开")
        assert any("页面打不开" in (hit.get("snippet") or "") and hit.get("session_id") == "s1" for hit in cjk_hits)
    finally:
        holder.close()


def test_trigram_opt_in_via_config_and_drop_stays_dropped(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("sessions:\n  fts_trigram: true\n", encoding="utf-8")
    db_path = tmp_path / "state.db"

    holder = StoreHolder(db_path=db_path)
    try:
        assert _fts_tables(holder) == {"messages_fts", "messages_fts_trigram"}
        assert holder._trigram_available is True

        # Explicit drop persists opt-out; once config opt-in is removed, reopen keeps single FTS.
        cfg.unlink()
        assert drop_trigram_fts(holder) is True
        assert _fts_tables(holder) == {"messages_fts"}
        assert holder._trigram_available is False
    finally:
        holder.close()

    reopened = StoreHolder(db_path=db_path)
    try:
        assert _fts_tables(reopened) == {"messages_fts"}
        assert reopened._trigram_available is False

        # Opt back in dynamically via helper.
        assert enable_trigram_fts(reopened) is True
        assert _fts_tables(reopened) == {"messages_fts", "messages_fts_trigram"}
        assert reopened._trigram_available is True
    finally:
        reopened.close()
