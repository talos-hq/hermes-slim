"""The lockless-gateway scan must degrade, not crash, where psutil is not installed."""

import sys

from persistence.sqlite._state import holders
from persistence.sqlite.admin import _reconcile


def test_holder_with_unreadable_argv_is_not_claimed_when_psutil_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(holders, "foreign_state_db_holders", lambda path: [(4242, str(path))])
    monkeypatch.setattr(holders, "_read_proc_argv", lambda pid: None)
    monkeypatch.setitem(sys.modules, "psutil", None)  # `import psutil` raises ImportError
    assert _reconcile._lockless_gateway_holder(tmp_path / "state.db") is None
