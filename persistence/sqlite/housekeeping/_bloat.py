"""Storage bloat mitigation for SQLite ``state.db`` (#210): reasoning deduplication."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

REASONING_DEDUPE_MIGRATION_KEY = "migration.reasoning_dedupe.v1"


def is_redundant_text_reasoning_details(reasoning_details: Any, primary_text: str) -> bool:
    """True only when *reasoning_details* is a pure text-only duplicate of *primary_text*
    with no provider metadata (no signature, id, data, encrypted_content, format, or index)."""
    if not primary_text or not isinstance(reasoning_details, list) or len(reasoning_details) != 1:
        return False
    entry = reasoning_details[0]
    if not isinstance(entry, dict) or set(entry.keys()) != {"type", "text"}:
        return False
    return entry.get("type") == "reasoning.text" and entry.get("text") == primary_text


def deduplicate_reasoning_values(
    reasoning: Any,
    reasoning_content: Any,
    reasoning_details: Any,
) -> tuple[Any, Any, Any]:
    """Drop redundant copies of identical reasoning text before inserting a message row.

    Preserves distinct values and any ``reasoning_details`` entries carrying provider
    metadata (signatures, encrypted payloads, indices, or multi-block structures).
    """
    primary = reasoning_content if isinstance(reasoning_content, str) and reasoning_content else None
    if primary is not None and isinstance(reasoning, str) and reasoning == primary:
        reasoning = None
    canonical_text = primary or (reasoning if isinstance(reasoning, str) and reasoning else None)
    if canonical_text is not None and is_redundant_text_reasoning_details(reasoning_details, canonical_text):
        reasoning_details = None
    return reasoning, reasoning_content, reasoning_details


def deduplicate_reasoning_rows(conn: sqlite3.Connection) -> dict[str, int]:
    """Idempotently NULL redundant ``reasoning`` and text-only ``reasoning_details`` copies
    in existing ``messages`` rows. Returns counts of updated rows."""
    cur = conn.execute(
        "UPDATE messages SET reasoning = NULL "
        "WHERE reasoning IS NOT NULL AND reasoning_content IS NOT NULL AND reasoning = reasoning_content"
    )
    reasoning_cleared = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

    details_cleared = 0
    rows = conn.execute(
        "SELECT id, COALESCE(reasoning_content, reasoning) AS primary_text, reasoning_details "
        "FROM messages "
        "WHERE reasoning_details IS NOT NULL AND COALESCE(reasoning_content, reasoning) IS NOT NULL"
    ).fetchall()
    clear_ids: list[tuple[int]] = []
    for row in rows:
        raw_details = row["reasoning_details"]
        primary_text = row["primary_text"]
        if not isinstance(raw_details, str) or not isinstance(primary_text, str):
            continue
        try:
            parsed = json.loads(raw_details)
        except ValueError:
            continue
        if is_redundant_text_reasoning_details(parsed, primary_text):
            clear_ids.append((int(row["id"]),))
    if clear_ids:
        conn.executemany("UPDATE messages SET reasoning_details = NULL WHERE id = ?", clear_ids)
        details_cleared = len(clear_ids)
    return {"reasoning_cleared": reasoning_cleared, "reasoning_details_cleared": details_cleared}


def run_reasoning_dedupe_migration_once(conn: sqlite3.Connection) -> dict[str, int]:
    """Run ``deduplicate_reasoning_rows`` once per database (idempotent via ``state_meta``)."""
    done = conn.execute(
        "SELECT 1 FROM state_meta WHERE key = ?", (REASONING_DEDUPE_MIGRATION_KEY,)
    ).fetchone()
    if done is not None:
        return {"reasoning_cleared": 0, "reasoning_details_cleared": 0}
    counts = deduplicate_reasoning_rows(conn)
    conn.execute(
        "INSERT INTO state_meta(key, value) VALUES (?, '1') "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (REASONING_DEDUPE_MIGRATION_KEY,),
    )
    conn.commit()
    return counts
