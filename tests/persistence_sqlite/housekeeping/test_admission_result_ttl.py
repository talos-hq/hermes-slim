"""TTL pruning for settled, retired, and orphaned ``gateway.admission.result.v1.*`` rows (#210)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gateway.session_results import admission_result, retain_result
from persistence.authority.vocabulary import RETRY_HORIZON_S
from persistence.conversation.sessions import NewSession
from persistence.sqlite.authority._admission_store import admit_session_input, claim_session_input
from persistence.sqlite.authority._runtime_ends import begin_runtime_epoch
from persistence.sqlite.conversation._store.sessions import get_session
from persistence.sqlite.conversation._store.terminal import ADMISSION_PREFIX, RESULT_PREFIX
from persistence.sqlite.housekeeping import _settled_results
from persistence.sqlite.housekeeping._bloat import (
    DEFAULT_ADMISSION_RESULT_TTL_S,
    admission_result_ttl_seconds,
    prune_expired_admission_results,
)

T0 = 1_800_000_000.0
DAY = 86400.0


def _settle(store, holder, epoch, sid: str, request: str) -> str:
    if get_session(holder, sid) is None:
        store.sessions.create(NewSession(session_id=sid, source="api_server"))
    admit_session_input(holder, epoch=epoch, principal_id="api", session_id=sid, request_id=request, payload={"text": request})
    row = claim_session_input(holder, epoch=epoch, session_id=sid)
    retain_result(
        store,
        epoch=epoch,
        row=row,
        result={"result": {"final_response": f"reply {request}", "completed": True, "messages": []}},
    )
    return row["admission_id"]


def test_settled_results_survive_within_ttl_and_prune_past_ttl(backend, scope_a, monkeypatch):
    clock = SimpleNamespace(now=T0)
    monkeypatch.setattr(_settled_results, "time", SimpleNamespace(time=lambda: clock.now))
    store = backend.open(scope_a)
    holder = store.holder()
    epoch = begin_runtime_epoch(holder, instance_id="owner")

    aid = _settle(store, holder, epoch, "live-chat", "req-1")
    # Initial pass records mark at T0; nothing pruned yet.
    assert store.maintenance.compact_settled_results() == 0
    assert store.state_meta.get(RESULT_PREFIX + aid) is not None

    # Past 7-day retry horizon, inside 30-day TTL: compacted, still present.
    clock.now = T0 + RETRY_HORIZON_S + DAY
    assert store.maintenance.compact_settled_results() == 1
    assert admission_result(store, aid)["result"]["final_response"] == "reply req-1"

    # Past 30-day TTL: row deleted from state_meta.
    clock.now = T0 + DEFAULT_ADMISSION_RESULT_TTL_S + 60.0
    store.maintenance.compact_settled_results()
    assert store.state_meta.get(RESULT_PREFIX + aid) is None


def test_unsettled_retired_and_orphaned_results_respect_ttl(backend, scope_a):
    store = backend.open(scope_a)
    holder = store.holder()
    epoch = begin_runtime_epoch(holder, instance_id="owner")

    unsettled_id = _settle(store, holder, epoch, "busy", "r-busy")
    holder._execute_write(
        lambda conn: conn.execute(
            "UPDATE session_admissions SET status='started', outcome=NULL WHERE admission_id=?",
            (unsettled_id,),
        )
    )
    # Seed a fresh retired admission, an expired retired admission, and a true orphan.
    ttl = 10 * DAY
    holder._execute_write(
        lambda conn: (
            conn.execute(
                "INSERT INTO state_meta(key, value) VALUES (?, ?)",
                (ADMISSION_PREFIX + "ret-fresh", json.dumps({"admission_id": "ret-fresh", "retired_at": T0 - 2 * DAY})),
            ),
            conn.execute(
                "INSERT INTO state_meta(key, value) VALUES (?, ?)",
                (RESULT_PREFIX + "ret-fresh", json.dumps({"result": {"final_response": "keep"}})),
            ),
            conn.execute(
                "INSERT INTO state_meta(key, value) VALUES (?, ?)",
                (ADMISSION_PREFIX + "ret-old", json.dumps({"admission_id": "ret-old", "retired_at": T0 - 20 * DAY})),
            ),
            conn.execute(
                "INSERT INTO state_meta(key, value) VALUES (?, ?)",
                (RESULT_PREFIX + "ret-old", json.dumps({"result": {"final_response": "drop"}})),
            ),
            conn.execute(
                "INSERT INTO state_meta(key, value) VALUES (?, ?)",
                (RESULT_PREFIX + "orphan-row", json.dumps({"result": {"final_response": "orphan"}})),
            ),
        )
    )

    pruned = holder._execute_write(
        lambda conn: prune_expired_admission_results(conn, ttl_seconds=ttl, now=T0, prune_retired=True)
    )
    assert pruned == 2
    assert store.state_meta.get(RESULT_PREFIX + "ret-old") is None
    assert store.state_meta.get(RESULT_PREFIX + "orphan-row") is None
    assert store.state_meta.get(RESULT_PREFIX + "ret-fresh") is not None
    assert store.state_meta.get(RESULT_PREFIX + unsettled_id) is not None


def test_profile_config_disables_or_clamps_ttl(tmp_path):
    db_path = tmp_path / "state.db"
    assert admission_result_ttl_seconds(db_path) == DEFAULT_ADMISSION_RESULT_TTL_S

    cfg = tmp_path / "config.yaml"
    cfg.write_text("sessions:\n  admission_result_ttl_days: 0\n", encoding="utf-8")
    assert admission_result_ttl_seconds(db_path) is None

    cfg.write_text("sessions:\n  admission_result_ttl_days: 2\n", encoding="utf-8")
    assert admission_result_ttl_seconds(db_path) == float(RETRY_HORIZON_S)

    cfg.write_text("sessions:\n  admission_result_ttl_days: 14\n", encoding="utf-8")
    assert admission_result_ttl_seconds(db_path) == 14 * DAY
