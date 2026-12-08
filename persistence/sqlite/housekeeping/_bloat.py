"""Storage bloat mitigation for SQLite ``state.db`` (#210): reasoning deduplication and admission-result TTL."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import hermes_yaml as yaml

from persistence.authority.vocabulary import RETRY_HORIZON_S, STEERING

from ..conversation._store.terminal import ADMISSION_PREFIX, RESULT_PREFIX

REASONING_DEDUPE_MIGRATION_KEY = "migration.reasoning_dedupe.v1"
ADMISSION_PRUNE_STATE_KEY = "gateway.admission.result_prune.v1"
FTS_TRIGRAM_META_KEY = "fts.trigram_enabled"
DEFAULT_ADMISSION_RESULT_TTL_DAYS = 30
DEFAULT_ADMISSION_RESULT_TTL_S = DEFAULT_ADMISSION_RESULT_TTL_DAYS * 86400.0
_PRUNE_MARK_INTERVAL_S = 3600.0
_PRUNE_MAX_ROWS = 256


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


def _read_profile_sessions_config(db_path: Path | None) -> dict[str, Any]:
    """Read the profile-local ``sessions`` dict from ``<db_dir>/config.yaml`` without process globals."""
    if db_path is None:
        return {}
    cfg_path = Path(db_path).parent / "config.yaml"
    if not cfg_path.is_file():
        return {}
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except Exception:  # health: allow BLE001 -- invalid user config falls back to defaults
        return {}
    if not isinstance(raw, dict):
        return {}
    sessions_cfg = raw.get("sessions")
    return sessions_cfg if isinstance(sessions_cfg, dict) else {}


def admission_result_ttl_seconds(db_path: Path | None) -> float | None:
    """Resolve ``sessions.admission_result_ttl_days`` in seconds (clamped >= ``RETRY_HORIZON_S``).

    Returns ``None`` when explicitly disabled (``0``, ``false``, or ``null``).
    """
    cfg = _read_profile_sessions_config(db_path)
    if "admission_result_ttl_days" not in cfg:
        return DEFAULT_ADMISSION_RESULT_TTL_S
    val = cfg["admission_result_ttl_days"]
    if val is None or val is False:
        return None
    try:
        days = float(val)
    except (TypeError, ValueError):
        return DEFAULT_ADMISSION_RESULT_TTL_S
    if days <= 0:
        return None
    return max(days * 86400.0, float(RETRY_HORIZON_S))


def _load_prune_state(conn: sqlite3.Connection) -> dict[str, Any]:
    saved = conn.execute("SELECT value FROM state_meta WHERE key = ?", (ADMISSION_PRUNE_STATE_KEY,)).fetchone()
    if saved is not None:
        try:
            state = json.loads(saved[0])
            waiting = state.get("waiting", {})
            if (
                isinstance(state, dict)
                and type(state.get("seq")) is int
                and isinstance(state.get("marks"), list)
                and isinstance(waiting, dict)
                and all(
                    isinstance(m, list)
                    and len(m) == 2
                    and isinstance(m[0], (int, float))
                    and type(m[1]) is int
                    for m in state["marks"]
                )
                and all(
                    isinstance(k, str) and k.isdecimal() and (v is None or isinstance(v, (int, float)))
                    for k, v in waiting.items()
                )
            ):
                return {"marks": state["marks"], "seq": state["seq"], "waiting": waiting}
        except (TypeError, ValueError):
            pass
    return {"marks": [], "seq": 0, "waiting": {}}


def _record_prune_mark(conn: sqlite3.Connection, state: dict[str, Any], now: float) -> None:
    unsettled = {
        str(seq)
        for (seq,) in conn.execute(
            "SELECT seq FROM session_admissions WHERE status != 'terminal' OR outcome = ?",
            (STEERING,),
        )
    }
    waiting = state["waiting"]
    for key, at in list(waiting.items()):
        if key in unsettled:
            waiting[key] = None
        elif at is None:
            if conn.execute("SELECT 1 FROM session_admissions WHERE seq = ?", (int(key),)).fetchone():
                waiting[key] = now
            else:
                del waiting[key]
    waiting.update(dict.fromkeys(unsettled - waiting.keys()))
    max_seq = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM session_admissions").fetchone()[0]
    state["marks"].append([now, int(max_seq)])


def _prune_due_mark(state: dict[str, Any], now: float, ttl_seconds: float) -> tuple[bool, list[Any] | None]:
    marks = state["marks"]
    aged = [m for m in marks if m[0] <= now - ttl_seconds]
    mark_due = not marks or (now - marks[-1][0] >= _PRUNE_MARK_INTERVAL_S)
    return mark_due, aged[-1] if aged else None


def _expired_result_keys(
    conn: sqlite3.Connection,
    *,
    cutoff: float,
    aged_seq: int | None,
    waiting: dict[str, float | None],
    limit: int,
    prune_retired: bool = False,
) -> list[tuple[str, int | None]]:
    """Return up to *limit* ``(state_meta.key, seq_or_none)`` pairs that are safe to delete."""
    prefix_glob = RESULT_PREFIX + "*"
    rows = conn.execute(
        "SELECT sm.key, sa.seq, sa.status, sa.outcome, sa.target_session_id, "
        "       s.ended_at, s.started_at, "
        "       (SELECT MAX(m.timestamp) FROM messages m WHERE m.session_id = sa.target_session_id) AS last_msg_ts "
        "FROM state_meta sm "
        "LEFT JOIN session_admissions sa ON sa.admission_id = substr(sm.key, ?) "
        "LEFT JOIN sessions s ON s.id = sa.target_session_id "
        "WHERE sm.key GLOB ?",
        (len(RESULT_PREFIX) + 1, prefix_glob),
    ).fetchall()
    victims: list[tuple[str, int | None]] = []
    for row in rows:
        if len(victims) >= limit:
            break
        key: str = row[0]
        seq, status, outcome = row[1], row[2], row[3]
        if seq is not None:
            # Live admission row: never delete unsettled or steering admissions.
            if status != "terminal" or outcome == STEERING:
                continue
            seq_key = str(seq)
            if seq_key in waiting:
                settled_at = waiting[seq_key]
                if settled_at is not None and settled_at <= cutoff:
                    victims.append((key, int(seq)))
                continue
            if aged_seq is not None and seq <= aged_seq:
                victims.append((key, int(seq)))
                continue
            ended_at, started_at, last_msg_ts = row[5], row[6], row[7]
            activity_ts = max(
                (t for t in (ended_at, started_at, last_msg_ts) if isinstance(t, (int, float))),
                default=None,
            )
            if ended_at is not None and activity_ts is not None and activity_ts <= cutoff:
                victims.append((key, int(seq)))
            continue

        # No live session_admissions row: check retired tombstone or orphan.
        admission_id = key[len(RESULT_PREFIX):]
        retired = conn.execute(
            "SELECT value FROM state_meta WHERE key = ?",
            (ADMISSION_PREFIX + admission_id,),
        ).fetchone()
        if retired is None:
            victims.append((key, None))
            continue
        if not prune_retired:
            continue
        try:
            retired_at = json.loads(retired[0]).get("retired_at")
        except (AttributeError, TypeError, ValueError):
            retired_at = None
        if isinstance(retired_at, (int, float)) and retired_at <= cutoff:
            victims.append((key, None))
    return victims


def expired_admission_results_due(
    conn: sqlite3.Connection,
    *,
    ttl_seconds: float | None = DEFAULT_ADMISSION_RESULT_TTL_S,
    now: float | None = None,
) -> bool:
    """Read-only probe: True when pruning has expired rows to delete or a new mark to record."""
    if ttl_seconds is None or ttl_seconds <= 0:
        return False
    has_results = conn.execute(
        "SELECT 1 FROM state_meta WHERE key GLOB ? LIMIT 1",
        (RESULT_PREFIX + "*",),
    ).fetchone()
    if has_results is None:
        return False
    ts = time.time() if now is None else float(now)
    state = _load_prune_state(conn)
    mark_due, aged = _prune_due_mark(state, ts, ttl_seconds)
    if mark_due:
        return True
    aged_seq = int(aged[1]) if aged is not None else None
    return bool(
        _expired_result_keys(conn, cutoff=ts - ttl_seconds, aged_seq=aged_seq, waiting=state["waiting"], limit=1)
    )


def prune_expired_admission_results(
    conn: sqlite3.Connection,
    *,
    ttl_seconds: float | None = DEFAULT_ADMISSION_RESULT_TTL_S,
    now: float | None = None,
    max_rows: int = _PRUNE_MAX_ROWS,
    prune_retired: bool = False,
) -> int:
    """Delete expired terminal, retired, and orphaned ``gateway.admission.result.v1.*`` rows.

    Returns the number of deleted ``state_meta`` rows. Unsettled/steering admissions and rows
    within *ttl_seconds* are never deleted.
    """
    if ttl_seconds is None or ttl_seconds <= 0:
        return 0
    has_results = conn.execute(
        "SELECT 1 FROM state_meta WHERE key GLOB ? LIMIT 1",
        (RESULT_PREFIX + "*",),
    ).fetchone()
    if has_results is None:
        return 0
    ts = time.time() if now is None else float(now)
    state = _load_prune_state(conn)
    before = json.dumps(state)
    mark_due, aged = _prune_due_mark(state, ts, ttl_seconds)
    if mark_due:
        _record_prune_mark(conn, state, ts)
        _, aged = _prune_due_mark(state, ts, ttl_seconds)
    aged_seq: int | None = None
    if aged is not None:
        state["marks"] = state["marks"][state["marks"].index(aged):]
        aged_seq = int(aged[1])
    victims = _expired_result_keys(
        conn,
        cutoff=ts - ttl_seconds,
        aged_seq=aged_seq,
        waiting=state["waiting"],
        limit=max_rows,
        prune_retired=prune_retired,
    )
    if victims:
        conn.executemany("DELETE FROM state_meta WHERE key = ?", ((key,) for key, _ in victims))
        for _, seq in victims:
            if seq is not None:
                state["waiting"].pop(str(seq), None)
    if aged_seq is not None and len(victims) < max_rows:
        state["seq"] = max(int(state["seq"]), aged_seq)
    after = json.dumps(state)
    if after != before:
        conn.execute(
            "INSERT INTO state_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (ADMISSION_PRUNE_STATE_KEY, after),
        )
    return len(victims)


def trigram_fts_enabled(holder: Any, cursor: sqlite3.Cursor) -> bool:
    """Whether ``messages_fts_trigram`` should be created/maintained for *holder*.

    Opt-in by default for fresh databases (``sessions.fts_trigram: true`` in profile ``config.yaml``
    or ``state_meta['fts.trigram_enabled'] == '1'``). Existing databases that already contain
    ``messages_fts_trigram`` keep it until explicitly opted out or dropped via ``drop_trigram_fts``.
    """
    cfg = _read_profile_sessions_config(getattr(holder, "db_path", None))
    if "fts_trigram" in cfg and cfg["fts_trigram"] is not None:
        return bool(cfg["fts_trigram"])
    try:
        row = cursor.execute(
            "SELECT value FROM state_meta WHERE key = ?", (FTS_TRIGRAM_META_KEY,)
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        val = str(row[0]).strip().lower()
        if val in ("1", "true", "yes", "on"):
            return True
        if val in ("0", "false", "no", "off"):
            return False
    exists = cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'messages_fts_trigram'"
    ).fetchone()
    return exists is not None


def drop_trigram_fts(holder: Any) -> bool:
    """Drop the optional ``messages_fts_trigram`` index, triggers, and view; persist opt-out."""
    def _drop(conn: sqlite3.Connection) -> bool:
        existed = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'messages_fts_trigram'"
        ).fetchone() is not None
        for trigger in ("messages_fts_trigram_insert", "messages_fts_trigram_delete", "messages_fts_trigram_update"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        conn.execute("DROP TABLE IF EXISTS messages_fts_trigram")
        conn.execute("DROP VIEW IF EXISTS messages_fts_trigram_src")
        conn.execute(
            "INSERT INTO state_meta(key, value) VALUES (?, '0') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (FTS_TRIGRAM_META_KEY,),
        )
        return existed

    dropped = bool(holder._execute_write(_drop))
    holder._trigram_available = False
    return dropped


def enable_trigram_fts(holder: Any) -> bool:
    """Opt a store into ``messages_fts_trigram``, building and backfilling the trigram index."""
    from .._schema import _ensure_fts_schema
    from .._schema_ddl import FTS_TRIGRAM_SQL

    def _enable(conn: sqlite3.Connection) -> bool:
        cursor = conn.cursor()
        conn.execute(
            "INSERT INTO state_meta(key, value) VALUES (?, '1') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (FTS_TRIGRAM_META_KEY,),
        )
        if not _ensure_fts_schema(holder, cursor, "messages_fts_trigram", FTS_TRIGRAM_SQL):
            return False
        cursor.execute("INSERT INTO messages_fts_trigram(messages_fts_trigram) VALUES('rebuild')")
        return True

    enabled = bool(holder._execute_write(_enable))
    holder._trigram_available = enabled
    return enabled


def probe_storage_bloat(
    conn: sqlite3.Connection,
    *,
    ttl_seconds: float | None = DEFAULT_ADMISSION_RESULT_TTL_S,
    now: float | None = None,
) -> dict[str, Any]:
    """Read-only summary of reclaimable bloat in ``state.db``."""
    dup_reasoning = conn.execute(
        "SELECT COUNT(*) FROM messages "
        "WHERE reasoning IS NOT NULL AND reasoning_content IS NOT NULL AND reasoning = reasoning_content"
    ).fetchone()[0]
    dup_details = 0
    for row in conn.execute(
        "SELECT COALESCE(reasoning_content, reasoning) AS primary_text, reasoning_details "
        "FROM messages "
        "WHERE reasoning_details IS NOT NULL AND COALESCE(reasoning_content, reasoning) IS NOT NULL"
    ).fetchall():
        primary_text, raw_details = row[0], row[1]
        if not isinstance(primary_text, str) or not isinstance(raw_details, str):
            continue
        try:
            parsed = json.loads(raw_details)
        except ValueError:
            continue
        if is_redundant_text_reasoning_details(parsed, primary_text):
            dup_details += 1
    expired_results = 0
    if ttl_seconds is not None and ttl_seconds > 0:
        ts = time.time() if now is None else float(now)
        state = _load_prune_state(conn)
        _, aged = _prune_due_mark(state, ts, ttl_seconds)
        aged_seq = int(aged[1]) if aged is not None else None
        expired_results = len(
            _expired_result_keys(
                conn,
                cutoff=ts - ttl_seconds,
                aged_seq=aged_seq,
                waiting=state["waiting"],
                limit=100_000,
                prune_retired=True,
            )
        )
    has_trigram = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'messages_fts_trigram'"
        ).fetchone()
        is not None
    )
    return {
        "duplicate_reasoning_rows": int(dup_reasoning),
        "duplicate_reasoning_details_rows": int(dup_details),
        "expired_admission_results": int(expired_results),
        "has_trigram_fts": has_trigram,
    }


def _unique_backup_path(db_path: Path, ts: float) -> Path:
    stamp = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y%m%d-%H%M%S")
    base = db_path.parent / f"{db_path.name}.bak.{stamp}"
    if not base.exists():
        return base
    suffix = 1
    while True:
        candidate = db_path.parent / f"{db_path.name}.bak.{stamp}.{suffix}"
        if not candidate.exists():
            return candidate
        suffix += 1


def rotate_state_db_backups(db_path: Path, *, keep_backups: int = 3) -> list[str]:
    """Keep the *keep_backups* newest ``<db_name>.bak.*`` files and remove older ones."""
    keep = max(0, int(keep_backups))
    prefix = f"{db_path.name}.bak."
    backups = sorted(
        (p for p in db_path.parent.iterdir() if p.is_file() and p.name.startswith(prefix)),
        key=lambda p: (p.stat().st_mtime, p.name),
        reverse=True,
    )
    removed: list[str] = []
    for stale in backups[keep:]:
        try:
            stale.unlink()
            removed.append(str(stale))
        except OSError:
            continue
    return removed


def vacuum_into_and_rotate(
    db_path: Path,
    *,
    keep_backups: int = 3,
    now: float | None = None,
) -> dict[str, Any]:
    """Compact *db_path* atomically via ``VACUUM INTO``, verify with ``PRAGMA quick_check``,
    swap into place with a timestamped backup of the pre-compaction file, and rotate backups.

    Callers MUST close all in-process SQLite handles to *db_path* before calling this function.
    """
    db_path = Path(db_path)
    ts = time.time() if now is None else float(now)
    size_before = db_path.stat().st_size if db_path.exists() else 0
    staged_path = db_path.parent / f"{db_path.name}.vacuum.{int(ts)}.{os.getpid()}.tmp"
    if staged_path.exists():
        staged_path.unlink()

    try:
        conn = sqlite3.connect(str(db_path), timeout=30.0)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM INTO ?", (str(staged_path),))
        finally:
            conn.close()

        check_conn = sqlite3.connect(f"file:{staged_path}?mode=ro", uri=True)
        try:
            rows = check_conn.execute("PRAGMA quick_check").fetchall()
        finally:
            check_conn.close()
        if not rows or any(str(r[0]).lower() != "ok" for r in rows):
            raise RuntimeError(f"Compacted state.db failed PRAGMA quick_check: {rows!r}")

        backup_path = _unique_backup_path(db_path, ts)
        if db_path.exists():
            os.replace(db_path, backup_path)
        for sidecar_suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + sidecar_suffix)
            if sidecar.exists():
                try:
                    sidecar.unlink()
                except OSError:
                    pass
        os.replace(staged_path, db_path)
        if os.name != "nt":
            try:
                os.chmod(db_path, 0o600)
            except OSError:
                pass
    except BaseException:
        if staged_path.exists():
            try:
                staged_path.unlink()
            except OSError:
                pass
        raise

    removed = rotate_state_db_backups(db_path, keep_backups=keep_backups)
    size_after = db_path.stat().st_size if db_path.exists() else 0
    return {
        "vacuumed": True,
        "size_before": int(size_before),
        "size_after": int(size_after),
        "backup_path": str(backup_path) if backup_path.exists() else None,
        "backups_removed": removed,
    }
