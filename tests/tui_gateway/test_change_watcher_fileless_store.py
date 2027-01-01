"""The room signature skips a room service whose store has no file."""

from types import SimpleNamespace

from tui_gateway import change_watcher, hosted_room_service


def test_a_room_service_without_a_store_file_is_skipped(tmp_path, monkeypatch):
    service = SimpleNamespace(
        db_path=None, store=object(), placement="profile", live_status_sig=lambda: {"room-1": "stalled"})
    monkeypatch.setattr(change_watcher, "_watched_homes", lambda: ())
    monkeypatch.setattr(hosted_room_service, "live_room_services", lambda: [service])

    assert "room-1" in change_watcher._groups_sig()
