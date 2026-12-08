"""Per-profile single-instance gateway lock prevents concurrent writers (#210)."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from gateway.status import acquire_gateway_runtime_lock, is_gateway_runtime_lock_active, release_gateway_runtime_lock
from persistence.core.errors import AuthorityRefusal
from persistence.sqlite.authority._runtime_ends import begin_runtime_epoch
from persistence_assembly import open_persistence, profile_scope

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_per_profile_gateway_lock_refuses_concurrent_process_and_epoch_takeover(tmp_path, monkeypatch):
    """A live process holding <profile>/gateway.lock blocks both a second gateway runtime
    lock acquisition and an unauthorized runtime_epoch bump, then releases cleanly on exit."""
    home = tmp_path / "profile-alpha"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))

    holder_code = textwrap.dedent(f"""\
        import os, sys, time
        sys.path.insert(0, {str(REPO_ROOT)!r})
        os.environ["HERMES_HOME"] = {str(home)!r}
        from gateway.status import acquire_gateway_runtime_lock, release_gateway_runtime_lock
        assert acquire_gateway_runtime_lock(), "child failed to acquire initial lock"
        print("LOCKED", flush=True)
        sys.stdin.readline()
        release_gateway_runtime_lock()
    """)
    env = {**os.environ, "HERMES_HOME": str(home), "PYTHONUNBUFFERED": "1"}
    child = subprocess.Popen(
        [sys.executable, "-c", holder_code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert child.stdout is not None and child.stdin is not None
        ready = child.stdout.readline().strip()
        assert ready == "LOCKED", f"child stderr: {child.stderr.read() if child.stderr else ''}"

        assert is_gateway_runtime_lock_active(home / "gateway.lock") is True
        assert acquire_gateway_runtime_lock() is False

        with open_persistence(profile_scope(home=home), eager=True) as store:
            holder = store._bound_store().holder()
            with pytest.raises(AuthorityRefusal, match="ownership_conflict"):
                begin_runtime_epoch(holder, instance_id="intruder")

        child.stdin.write("release\n")
        child.stdin.flush()
        child.wait(timeout=10)
        assert child.returncode == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)

    assert is_gateway_runtime_lock_active(home / "gateway.lock") is False
    assert acquire_gateway_runtime_lock() is True
    try:
        with open_persistence(profile_scope(home=home), eager=True) as store:
            holder = store._bound_store().holder()
            assert begin_runtime_epoch(holder, instance_id="authorized") >= 1
    finally:
        release_gateway_runtime_lock()
