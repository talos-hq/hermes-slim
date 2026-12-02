"""Multi-bot Telegram outage and recovery behavior tests (#91).

Covers the concrete multi-bot recovery defects across default + secondary profiles:
1. Secondary adapter replacement lookup must stay profile-scoped (never hijack default bot).
2. Transient NetworkError during 409 Conflict recovery must remain retryable (never retryable=False).
3. Secondary fatal-error & reconnect lifecycle must never strand a secondary bot:
   - queue reconnect even if disconnect/record raises,
   - post-install redelivery failure must not disconnect/zombify the installed adapter,
   - transient exception in the backoff/attention tail must not kill the reconnect loop,
   - runtime-triggered reconnect must isolate ContextVars and clear needs_attention on recovery.
4. Secondary profiles connect concurrently at boot so one unreachable secondary cannot block peers.
5. Primary and secondary Telegram reconnects trigger recover_served_native_rows for queued admissions.
"""

from __future__ import annotations

import asyncio
import contextvars
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.run import GatewayRunner
from plugins.platforms.telegram.adapter import TelegramAdapter


def _make_telegram_adapter(token: str, *, owner_profile: str | None = None) -> TelegramAdapter:
    cfg = PlatformConfig(enabled=True, token=token, extra={"base_url": "http://127.0.0.1:1/bot"})
    adapter = TelegramAdapter(cfg)
    if owner_profile is not None:
        adapter._owner_profile = owner_profile
        adapter._hermes_profile_name = owner_profile
    return adapter


class TestSecondaryReplacementAdapterIsolation:
    def test_secondary_never_hijacks_default_bot_and_finds_own_replacement(self):
        default_live = _make_telegram_adapter("111:default")
        default_live._bot = MagicMock(name="default_bot")

        alpha_old = _make_telegram_adapter("222:alpha", owner_profile="alpha")
        alpha_old._bot = None

        alpha_new = _make_telegram_adapter("222:alpha", owner_profile="alpha")
        alpha_new._bot = MagicMock(name="alpha_bot")

        runner = SimpleNamespace(
            adapters={Platform.TELEGRAM: default_live},
            _profile_adapters={"alpha": {}},
        )
        alpha_old.gateway_runner = runner

        # While alpha is still reconnecting, it MUST NOT return the default profile's live bot.
        assert alpha_old._replacement_telegram_adapter() is None

        # Once alpha's own replacement is installed, it resolves alpha_new (not default_live).
        runner._profile_adapters["alpha"][Platform.TELEGRAM] = alpha_new
        assert alpha_old._replacement_telegram_adapter() is alpha_new

    def test_secondary_finds_replacement_when_default_has_no_telegram(self):
        alpha_old = _make_telegram_adapter("222:alpha", owner_profile="alpha")
        alpha_old._bot = None
        alpha_new = _make_telegram_adapter("222:alpha", owner_profile="alpha")
        alpha_new._bot = MagicMock(name="alpha_bot")

        runner = SimpleNamespace(
            adapters={},
            _profile_adapters={"alpha": {Platform.TELEGRAM: alpha_new}},
        )
        alpha_old.gateway_runner = runner

        assert alpha_old._replacement_telegram_adapter() is alpha_new


class TestConflictNetworkErrorRemainsRetryable:
    @pytest.mark.asyncio
    async def test_network_error_during_conflict_retry_does_not_mark_non_retryable(self):
        from telegram.error import Conflict, NetworkError

        adapter = _make_telegram_adapter("222:alpha", owner_profile="alpha")
        updater = SimpleNamespace(running=False, stop=AsyncMock())
        adapter._app = SimpleNamespace(updater=updater, bot=None)
        adapter._running = True
        adapter._polling_conflict_count = 4  # on the final conflict attempt (MAX_CONFLICT_RETRIES=5)
        adapter._polling_error_callback_ref = lambda _e: None

        network_handled: list[Exception] = []

        async def _fake_net_handler(err):
            network_handled.append(err)

        adapter._start_polling_once = AsyncMock(side_effect=NetworkError("502 Bad Gateway"))
        adapter._handle_polling_network_error = _fake_net_handler
        adapter._handoff_polling_fatal_error = AsyncMock()

        with patch("plugins.platforms.telegram.adapter.asyncio.sleep", new=AsyncMock()):
            await adapter._handle_polling_conflict(Conflict("terminated by other getUpdates"))
            if adapter._polling_error_task is not None:
                await adapter._polling_error_task

        # Must NOT burn the final conflict retry into a permanent retryable=False fatal error!
        assert not (adapter.has_fatal_error and not adapter.fatal_error_retryable), (
            f"transient network error during conflict recovery permanently killed bot: "
            f"code={adapter.fatal_error_code} retryable={adapter.fatal_error_retryable}"
        )
        assert network_handled, "expected transient NetworkError to hand off to retryable network recovery"


class TestSecondaryFatalAndReconnectResilience:
    def _bare_runner(self) -> GatewayRunner:
        runner = GatewayRunner.__new__(GatewayRunner)
        runner._running = True
        runner._shutdown_event = asyncio.Event()
        runner.config = GatewayConfig()
        runner.adapters = {}
        runner._failed_platforms = {}
        runner._profile_adapters = {}
        runner._profile_failed_platforms = {}
        runner._profile_configs = {}
        runner._background_tasks = set()
        runner._primary_profile_name = "default"
        runner._sync_voice_mode_state_to_adapter = MagicMock()
        runner._schedule_planned_restart_replay = MagicMock()
        runner._schedule_resume_pending_sessions = MagicMock()
        runner._update_platform_runtime_status = MagicMock()
        runner._flag_reconnect_needs_attention = MagicMock()
        runner._routed_profile_home = MagicMock(return_value=None)
        runner._redeliver_failed_obligations_for_platform = AsyncMock()
        runner._safe_adapter_disconnect = AsyncMock()
        runner._adapter_disconnect_timeout_secs = MagicMock(return_value=1.0)
        return runner

    @pytest.mark.asyncio
    async def test_fatal_handler_schedules_reconnect_even_if_disconnect_raises(self):
        runner = self._bare_runner()
        adapter = SimpleNamespace(
            fatal_error_retryable=True,
            fatal_error_code="network_error",
            fatal_error_message="lost",
            _held_inbound=[],
        )
        runner._profile_adapters["alpha"] = {Platform.TELEGRAM: adapter}
        runner._safe_adapter_disconnect = AsyncMock(side_effect=RuntimeError("socket hang"))
        scheduled: list[tuple[str, Platform]] = []

        def _fake_schedule(profile_name, platform, _adapter):
            scheduled.append((profile_name, platform))

        runner._schedule_secondary_profile_reconnect = _fake_schedule

        await runner._handle_profile_adapter_fatal_error("alpha", Platform.TELEGRAM, adapter)

        assert Platform.TELEGRAM not in runner._profile_adapters["alpha"]
        assert scheduled == [("alpha", Platform.TELEGRAM)]

    @pytest.mark.asyncio
    async def test_post_install_redelivery_error_does_not_disconnect_or_zombify_adapter(self):
        runner = self._bare_runner()
        predecessor = SimpleNamespace(fatal_error_retryable=True, _held_inbound=[])
        fresh = SimpleNamespace(
            fatal_error_retryable=True,
            has_fatal_error=False,
            send_path_degraded=False,
            DEGRADED_STATUS_MESSAGE="",
            _held_inbound=[],
        )
        runner._secondary_reconnect_attempt = AsyncMock(return_value=(fresh, True))
        runner._redeliver_failed_obligations_for_platform = AsyncMock(side_effect=RuntimeError("db busy"))

        with patch("gateway.run._reconnect_backoff", return_value=0.0):
            await runner._run_secondary_profile_reconnect("alpha", Platform.TELEGRAM, predecessor)

        # Fresh adapter must remain installed and MUST NOT be disconnected.
        assert runner._profile_adapters["alpha"][Platform.TELEGRAM] is fresh
        runner._safe_adapter_disconnect.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_backoff_tail_exception_does_not_kill_secondary_reconnect_loop(self):
        runner = self._bare_runner()
        predecessor = SimpleNamespace(fatal_error_retryable=True, _held_inbound=[])
        bad_attempt = SimpleNamespace(fatal_error_retryable=True, has_fatal_error=False, _held_inbound=[])
        good_attempt = SimpleNamespace(
            fatal_error_retryable=True,
            has_fatal_error=False,
            send_path_degraded=False,
            DEGRADED_STATUS_MESSAGE="",
            _held_inbound=[],
        )
        runner._secondary_reconnect_attempt = AsyncMock(side_effect=[(bad_attempt, False), (good_attempt, True)])
        runner._flag_reconnect_needs_attention = MagicMock(side_effect=[RuntimeError("status disk error"), None])

        with patch("gateway.run._reconnect_backoff", return_value=0.0):
            await runner._run_secondary_profile_reconnect("alpha", Platform.TELEGRAM, predecessor)

        assert runner._profile_adapters["alpha"][Platform.TELEGRAM] is good_attempt
        assert runner._secondary_reconnect_attempt.await_count == 2

    @pytest.mark.asyncio
    async def test_runtime_secondary_reconnect_isolates_context_and_clears_needs_attention(self):
        runner = self._bare_runner()
        marker = contextvars.ContextVar("secondary_scope_marker", default="launch")
        seen_in_task: list[str] = []
        predecessor = SimpleNamespace(fatal_error_retryable=True, _held_inbound=[])
        fresh = SimpleNamespace(
            fatal_error_retryable=True,
            has_fatal_error=False,
            send_path_degraded=False,
            DEGRADED_STATUS_MESSAGE="",
            _held_inbound=[],
        )

        async def _attempt(_profile, _platform, _pred):
            seen_in_task.append(marker.get())
            return fresh, True

        runner._secondary_reconnect_attempt = _attempt

        token = marker.set("leaked-alpha-scope")
        try:
            runner._schedule_secondary_profile_reconnect("alpha", Platform.TELEGRAM, predecessor)
            task = runner._profile_failed_platforms["alpha"][Platform.TELEGRAM]
            await task
        finally:
            marker.reset(token)

        assert seen_in_task == ["launch"], f"reconnect task inherited leaked scope: {seen_in_task}"
        # Status must clear needs_attention & retrying_since upon recovery.
        runner._update_platform_runtime_status.assert_called()
        kwargs = runner._update_platform_runtime_status.call_args.kwargs
        assert kwargs.get("needs_attention") is False
        assert kwargs.get("retrying_since") is None


class TestConcurrentSecondaryBootAndNativeRecovery:
    @pytest.mark.asyncio
    async def test_secondary_profiles_boot_concurrently_so_down_peer_does_not_block_healthy_peer(self, tmp_path):
        runner = GatewayRunner.__new__(GatewayRunner)
        runner.config = GatewayConfig()
        runner._multiplex_on = MagicMock(return_value=True)
        runner._primary_profile_name = "default"
        runner._primary_resource_claims = MagicMock(return_value={})
        runner._record_served_profiles = MagicMock()
        runner._restore_secondary_completion_ledgers = MagicMock()
        runner._profile_configs = {}
        runner._profile_adapters = {}

        alpha_home = tmp_path / "alpha"
        beta_home = tmp_path / "beta"
        alpha_home.mkdir()
        beta_home.mkdir()

        beta_done = asyncio.Event()
        order: list[str] = []

        async def _fake_start_one(profile_name, _home, _claimed):
            if profile_name == "alpha":
                await asyncio.wait_for(beta_done.wait(), timeout=2.0)
                order.append("alpha")
                return 0
            order.append("beta")
            beta_done.set()
            return 1

        runner._start_one_profile_adapters = _fake_start_one

        with (
            patch("gateway.run._multiplex_profile_homes", return_value=[("alpha", alpha_home), ("beta", beta_home)]),
            patch("hermes_cli.profiles.profiles_to_serve", return_value=[]),
            patch("gateway.run_profile_reconcile.profile_serve_signature", return_value=("sig",)),
        ):
            connected = await runner._start_secondary_profile_adapters()

        assert connected == 1
        assert order == ["beta", "alpha"], f"expected beta to finish before slow alpha (concurrent boot), got {order}"

    @pytest.mark.asyncio
    async def test_primary_and_secondary_reconnect_trigger_native_session_recovery(self):
        runner = GatewayRunner.__new__(GatewayRunner)
        runner._running = True
        runner.adapters = {}
        runner._profile_adapters = {}
        runner._profile_failed_platforms = {}
        runner._background_tasks = set()
        runner.delivery_router = SimpleNamespace(adapters={})
        runner._failed_platforms = {Platform.TELEGRAM: {"predecessor": SimpleNamespace(_held_inbound=[])}}
        runner._publish_primary_adapter = MagicMock(
            side_effect=lambda p, a: runner.adapters.__setitem__(p, a)
        )
        runner._update_platform_runtime_status = MagicMock()
        runner._schedule_planned_restart_replay = MagicMock()
        runner._redeliver_failed_obligations_for_platform = AsyncMock()
        runner._schedule_resume_pending_sessions = MagicMock()
        runner._sync_voice_mode_state_to_adapter = MagicMock()
        runner._safe_adapter_disconnect = AsyncMock()

        primary_adapter = SimpleNamespace(
            send_path_degraded=False, DEGRADED_STATUS_MESSAGE="", _held_inbound=[]
        )
        secondary_adapter = SimpleNamespace(
            send_path_degraded=False,
            DEGRADED_STATUS_MESSAGE="",
            has_fatal_error=False,
            fatal_error_retryable=True,
            _held_inbound=[],
        )
        runner._secondary_reconnect_attempt = AsyncMock(return_value=(secondary_adapter, True))

        with patch("gateway.run_runtime.recover_served_native_rows", new=AsyncMock()) as mock_recover:
            await runner._install_reconnected_adapter(Platform.TELEGRAM, primary_adapter)
            await runner._run_secondary_profile_reconnect(
                "alpha", Platform.TELEGRAM, SimpleNamespace(fatal_error_retryable=True, _held_inbound=[])
            )
            # Yield so any scheduled background recovery tasks run.
            await asyncio.sleep(0)
            if runner._background_tasks:
                await asyncio.gather(*list(runner._background_tasks), return_exceptions=True)

        assert mock_recover.await_count >= 2, (
            f"expected recover_served_native_rows on both primary and secondary reconnect, got {mock_recover.await_count}"
        )
