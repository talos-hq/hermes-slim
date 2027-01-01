"""Leaving an ignored channel drops its "is typing" bookkeeping, whichever threads it was tracked under."""

import asyncio

from gateway.config import PlatformConfig
from plugins.platforms.slack.adapter import SlackAdapter


def test_stop_typing_forgets_every_tracked_thread_of_an_ignored_channel():
    adapter = SlackAdapter(PlatformConfig(enabled=True, token="xoxb-fake", extra={"ignored_channels": ["C_IGNORED"]}))
    kept = ("T1", "C_OTHER", "1.0")
    for key in (("T1", "C_IGNORED", "1.0"), ("T1", "C_IGNORED", "2.0"), kept):
        adapter._active_status_threads[key] = {"thread_ts": key[2], "team_id": key[0]}

    asyncio.run(adapter.stop_typing("C_IGNORED"))

    assert set(adapter._active_status_threads) == {kept}
