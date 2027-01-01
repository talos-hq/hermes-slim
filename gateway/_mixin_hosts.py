"""Members the host classes provide to mixins whose files have no room to declare them.

For the type checker only: nothing imports this module at runtime.
"""
from __future__ import annotations

from collections import OrderedDict
from typing import Any
from gateway.run_platform_reconcile import BuildPrint
from gateway.delivery import DeliveryRouter
from gateway.config import GatewayConfig
from gateway.platforms.event import MessageEvent
from gateway.pairing import PairingStore
from pathlib import Path
from gateway.hooks import ProfileHookRegistries
from gateway.session import SessionSource
from gateway.session import SessionStore
import contextlib
import asyncio
import threading

from gateway.authz_mixin import GatewayAuthorizationMixin
from gateway.config import Platform
from gateway.platforms.base import BasePlatformAdapter
from gateway.run import GatewayRunner
from gateway.run_adapters import GatewayAdapterLifecycleMixin
from gateway.run_agent_cache import GatewayAgentCacheMixin
from gateway.run_busy import GatewayBusySessionMixin
from gateway.run_config_loaders import GatewayConfigLoadersMixin
from gateway.run_goals import GatewayGoalsMixin
from gateway.run_inbound import GatewayInboundMixin
from gateway.run_inbound_transcription import GatewayInboundTranscriptionMixin
from gateway.run_notifications import GatewayNotificationsMixin
from gateway.run_notifications_restart import GatewayRestartNoticeMixin
from gateway.run_notifications_update import GatewayUpdateNotificationsMixin
from gateway.run_platform_reconcile import GatewayPlatformReconcileMixin
from gateway.run_plugin_injection import GatewayPluginInjectionMixin
from gateway.run_plugin_rewire import GatewayPluginRewireMixin
from gateway.run_runtime_init import GatewayRuntimeInitMixin
from gateway.run_shutdown import GatewayShutdownMixin
from gateway.run_startup import GatewayStartupMixin
from gateway.run_topics import GatewayTopicThreadsMixin
from gateway.run_turn import GatewayTurnMixin
from gateway.run_turn_persistence import GatewayTurnPersistenceMixin
from gateway.run_turn_prepare import GatewayTurnPrepareMixin
from gateway.run_voice import GatewayVoiceMixin
from gateway.slash_commands import GatewaySlashCommandsMixin
from gateway.slash_commands_session import GatewaySessionCommandsMixin
from gateway.slash_commands_status import GatewayStatusCommandsMixin
from typing import Optional


class GatewayInboundMixinHost:
    """Members of the host class that ``GatewayInboundMixin`` uses."""

    _admit_bot_chain = GatewayAuthorizationMixin._admit_bot_chain
    _admit_bot_message_for_source = GatewayRunner._admit_bot_message_for_source
    _admit_command_turn = GatewayBusySessionMixin._admit_command_turn
    _agent_has_active_subagents = GatewayBusySessionMixin._agent_has_active_subagents
    _async_profile_scope_for_source = GatewayTurnMixin._async_profile_scope_for_source
    _authorization_home_for_source = GatewayAuthorizationMixin._authorization_home_for_source
    _begin_session_run_generation = GatewayAgentCacheMixin._begin_session_run_generation
    _busy_interrupt_and_ack = GatewayBusySessionMixin._busy_interrupt_and_ack
    _busy_skill_turn = GatewayBusySessionMixin._busy_skill_turn
    _claim_active_session_slot = GatewayBusySessionMixin._claim_active_session_slot
    _current_session_run_generation = GatewayAgentCacheMixin._current_session_run_generation
    _dispatch_busy_slash_command = GatewayBusySessionMixin._dispatch_busy_slash_command
    _drop_turn_slot = GatewayAgentCacheMixin._drop_turn_slot
    _effective_busy_input_mode = GatewayConfigLoadersMixin._effective_busy_input_mode
    _effective_busy_text_mode = GatewayConfigLoadersMixin._effective_busy_text_mode
    _enqueue_fifo = GatewayBusySessionMixin._enqueue_fifo
    _external_drain_active: bool
    _fold_into_running_turn = GatewayBusySessionMixin._fold_into_running_turn
    _gateway_idle_command_handlers = GatewayBusySessionMixin._gateway_idle_command_handlers
    _gateway_plain_command_handlers = GatewayBusySessionMixin._gateway_plain_command_handlers
    _get_unauthorized_dm_behavior = GatewayAuthorizationMixin._get_unauthorized_dm_behavior
    _handle_blueprint_command = GatewayBusySessionMixin._handle_blueprint_command
    _handle_context_command = GatewayStatusCommandsMixin._handle_context_command
    _handle_message_with_agent = GatewayTurnMixin._handle_message_with_agent
    _handle_protected_busy_wake = GatewayBusySessionMixin._handle_protected_busy_wake
    _handle_reset_command = GatewaySessionCommandsMixin._handle_reset_command
    _handle_status_command = GatewayStatusCommandsMixin._handle_status_command
    _handle_undo_command = GatewaySessionCommandsMixin._handle_undo_command
    _intake_adapter_for = GatewayAuthorizationMixin._intake_adapter_for
    _interrupt_running_turn = GatewayAgentCacheMixin._interrupt_running_turn
    _is_session_run_current = GatewayAgentCacheMixin._is_session_run_current
    _is_session_running = GatewayRunner._is_session_running
    _is_telegram_topic_root_lobby = GatewayTopicThreadsMixin._is_telegram_topic_root_lobby
    _maybe_confirm_destructive_slash = GatewayBusySessionMixin._maybe_confirm_destructive_slash
    _mute_drops = GatewaySlashCommandsMixin._mute_drops
    _pairing_store_for = GatewayAuthorizationMixin._pairing_store_for
    _peek_session_state = GatewayRunner._peek_session_state
    _persist_active_agents = GatewayAgentCacheMixin._persist_active_agents
    _queue_during_drain_enabled = GatewayBusySessionMixin._queue_during_drain_enabled
    _queue_or_replace_pending_event = GatewayBusySessionMixin._queue_or_replace_pending_event
    _queue_startup_restore_event = GatewayStartupMixin._queue_startup_restore_event
    _redirect_active_turn = GatewayBusySessionMixin._redirect_active_turn
    _release_running_agent_state = GatewayAgentCacheMixin._release_running_agent_state
    _release_turn_lease = GatewayAgentCacheMixin._release_turn_lease
    _rescue_orphaned_overflow = GatewayBusySessionMixin._rescue_orphaned_overflow
    _resolve_busy_steer_or_redirect = GatewayBusySessionMixin._resolve_busy_steer_or_redirect
    _resolve_session_agent_runtime = GatewayTurnPrepareMixin._resolve_session_agent_runtime
    _restore_session_model_override = GatewayAgentCacheMixin._restore_session_model_override
    _route_plaintext_approval_while_busy = GatewayBusySessionMixin._route_plaintext_approval_while_busy
    _route_stop_epoch = GatewayBusySessionMixin._route_stop_epoch
    _run_post_turn_hooks = GatewayGoalsMixin._run_post_turn_hooks
    _scale_to_zero_note_real_inbound = GatewayShutdownMixin._scale_to_zero_note_real_inbound
    _send_busy_ack_reply = GatewayBusySessionMixin._send_busy_ack_reply
    _send_command_ack = GatewayBusySessionMixin._send_command_ack
    _session_has_compression_in_flight = GatewayBusySessionMixin._session_has_compression_in_flight
    _should_send_telegram_lobby_reminder = GatewayTopicThreadsMixin._should_send_telegram_lobby_reminder
    _slash_access_reply = GatewayBusySessionMixin._slash_access_reply
    _steer_running_agent = GatewayBusySessionMixin._steer_running_agent
    _steer_text_with_origin = GatewayBusySessionMixin._steer_text_with_origin
    _telegram_topic_root_lobby_message = GatewayTopicThreadsMixin._telegram_topic_root_lobby_message
    _telegram_topic_root_new_message = GatewayTopicThreadsMixin._telegram_topic_root_new_message


class GatewayNotificationsMixinHost:
    """Members of the host class that ``GatewayNotificationsMixin`` uses."""

    adapters: dict[Platform, BasePlatformAdapter]
    session_store: SessionStore
    _completion_deliveries_delivered: OrderedDict[tuple[str, str, object], None]
    _completion_notification_batches: dict[tuple[str, ...], list[tuple[str, dict, asyncio.Future]]]
    _completion_notification_batch_tasks: dict[tuple[str, ...], asyncio.Task]
    _completion_notification_batch_flush_tasks: set[asyncio.Task]
    _adapter_for_source = GatewayRunner._adapter_for_source
    _completion_deliveries_inflight: set[tuple[str, str, object]]
    _completion_delivery_lock: threading.Lock
    _completion_delivery_retention: int
    _completion_notification_batch_window: float
    _delivery_adapter_for = GatewayAuthorizationMixin._delivery_adapter_for
    _get_cached_session_source = GatewayRunner._get_cached_session_source
    _ledger_uncertain_streamed_final = GatewayTurnPersistenceMixin._ledger_uncertain_streamed_final
    _load_background_notifications_mode = GatewayConfigLoadersMixin._load_background_notifications_mode
    _open_session_db_for_active_scope = GatewayRunner._open_session_db_for_active_scope
    _reply_anchor_for_event: Any  # run.py binds the base module's function as a staticmethod
    _resolve_profile_home_for_source = GatewayRunner._resolve_profile_home_for_source
    _restored_source = GatewayAuthorizationMixin._restored_source
    _restored_transport_trusted = GatewayAuthorizationMixin._restored_transport_trusted
    _routed_primary_adapter = GatewayAuthorizationMixin._routed_primary_adapter
    _running: bool
    _session_db_init_error: Optional[str]
    _thread_metadata_for_source = GatewayRunner._thread_metadata_for_source
    _track_task_in = GatewayAdapterLifecycleMixin._track_task_in
    _transport_owner = GatewayAuthorizationMixin._transport_owner


class GatewayShutdownMixinHost:
    """Members of the host class that ``GatewayShutdownMixin`` uses."""

    _CLEANUP_TIMEOUT_S = GatewayRunner._CLEANUP_TIMEOUT_S
    _STUCK_LOOP_FILE = GatewayRunner._STUCK_LOOP_FILE
    _STUCK_LOOP_THRESHOLD = GatewayRunner._STUCK_LOOP_THRESHOLD
    _authorization_adapter = GatewayAuthorizationMixin._authorization_adapter
    _background_tasks: set
    _bounded_adapter_teardown = GatewayAdapterLifecycleMixin._bounded_adapter_teardown
    _cancel_secondary_profile_reconnect_tasks = GatewayAdapterLifecycleMixin._cancel_secondary_profile_reconnect_tasks
    _clear_plugin_message_injector = GatewayPluginInjectionMixin._clear_plugin_message_injector
    _get_cached_session_source = GatewayRunner._get_cached_session_source
    _launchd_exit_timeout_s: Optional[float]
    _peek_session_state = GatewayRunner._peek_session_state
    _pending_messages = GatewayRunner._pending_messages
    _persist_active_agents = GatewayAgentCacheMixin._persist_active_agents
    _release_running_agent_state = GatewayAgentCacheMixin._release_running_agent_state
    _resolve_profile_home_for_source = GatewayRunner._resolve_profile_home_for_source
    _restart_drain_timeout: float
    _restart_task: Optional[asyncio.Task]
    _running_agent_count = GatewayRunner._running_agent_count
    _running_agents = GatewayRunner._running_agents
    _serving_state = GatewayStartupMixin._serving_state
    _sessions_map = GatewayRunner._sessions_map
    _shutdown_event: asyncio.Event
    _snapshot_running_agents = GatewayRunner._snapshot_running_agents
    _suspend_after_status_goodbye = GatewayStartupMixin._suspend_after_status_goodbye
    _track_task_in = GatewayAdapterLifecycleMixin._track_task_in
    _update_runtime_status = GatewayRunner._update_runtime_status
    async_session_store = GatewayRunner.async_session_store
    config = GatewayRunner.config
    session_store: SessionStore


class GatewayStartupMixinHost:
    """Members of the host class that ``GatewayStartupMixin`` uses."""

    _authorization_adapter = GatewayAuthorizationMixin._authorization_adapter
    _canonicalize = GatewayAdapterLifecycleMixin._canonicalize
    _connect_initial_adapter_with_timeout = GatewayAdapterLifecycleMixin._connect_initial_adapter_with_timeout
    _delivery_adapter_for = GatewayAuthorizationMixin._delivery_adapter_for
    _drain_control_watcher = GatewayShutdownMixin._drain_control_watcher
    _draining: bool
    _evict_cached_agent = GatewayAgentCacheMixin._evict_cached_agent
    _external_drain_active: bool
    _handle_message = GatewayInboundMixin._handle_message
    _handoff_repoint_with_topic_binding = GatewayTopicThreadsMixin._handoff_repoint_with_topic_binding
    _handoff_source_session_id = GatewayTopicThreadsMixin._handoff_source_session_id
    _install_plugin_message_injector = GatewayPluginInjectionMixin._install_plugin_message_injector
    _intake_adapter_for = GatewayAuthorizationMixin._intake_adapter_for
    _is_session_running = GatewayRunner._is_session_running
    _is_user_authorized_for_source = GatewayRunner._is_user_authorized_for_source
    _log_scale_to_zero_not_armed_reason = GatewayShutdownMixin._log_scale_to_zero_not_armed_reason
    _media_delivery_scope_for_source = GatewayTurnMixin._media_delivery_scope_for_source
    _note_boot_platform_signature = GatewayPlatformReconcileMixin._note_boot_platform_signature
    _peek_session_state = GatewayRunner._peek_session_state
    _persist_active_agents = GatewayAgentCacheMixin._persist_active_agents
    _prepare_primary_adapter = GatewayPlatformReconcileMixin._prepare_primary_adapter
    _primary_build_print = GatewayPlatformReconcileMixin._primary_build_print
    _primary_platform_wanted = GatewayPlatformReconcileMixin._primary_platform_wanted
    _publish_primary_adapter = GatewayAdapterLifecycleMixin._publish_primary_adapter
    _reconnect_queue_entry = GatewayAdapterLifecycleMixin._reconnect_queue_entry
    _release_running_agent_state = GatewayAgentCacheMixin._release_running_agent_state
    _replay_pending_planned_restart_notification = GatewayNotificationsMixin._replay_pending_planned_restart_notification
    _request_clean_exit = GatewayAdapterLifecycleMixin._request_clean_exit
    _restart_drain_timeout: float
    _restored_source = GatewayAuthorizationMixin._restored_source
    _retain_background_task = GatewayAdapterLifecycleMixin._retain_background_task
    _run_process_watcher = GatewayNotificationsMixin._run_process_watcher
    _safe_adapter_disconnect = GatewayAdapterLifecycleMixin._safe_adapter_disconnect
    _scale_to_zero_idle_timeout_seconds = GatewayShutdownMixin._scale_to_zero_idle_timeout_seconds
    _scale_to_zero_should_arm = GatewayShutdownMixin._scale_to_zero_should_arm
    _scale_to_zero_watcher = GatewayShutdownMixin._scale_to_zero_watcher
    _schedule_update_notification_watch = GatewayUpdateNotificationsMixin._schedule_update_notification_watch
    _send_restart_notification = GatewayRestartNoticeMixin._send_restart_notification
    _send_session_db_warning_notifications = GatewayNotificationsMixin._send_session_db_warning_notifications
    _send_update_notification = GatewayUpdateNotificationsMixin._send_update_notification
    _session_state = GatewayRunner._session_state
    _spawn_reconnect_watcher = GatewayAdapterLifecycleMixin._spawn_reconnect_watcher
    _spawn_supervised = GatewayAdapterLifecycleMixin._spawn_supervised
    _start_heartbeat_poller = GatewayGoalsMixin._start_heartbeat_poller
    _start_secondary_profile_adapters = GatewayAdapterLifecycleMixin._start_secondary_profile_adapters
    _subscribe_plugin_rewire = GatewayPluginRewireMixin._subscribe_plugin_rewire
    _suspend_stuck_loop_sessions = GatewayShutdownMixin._suspend_stuck_loop_sessions
    _track_task_in = GatewayAdapterLifecycleMixin._track_task_in
    _unserved_shared_ingress_warnings = GatewayAdapterLifecycleMixin._unserved_shared_ingress_warnings
    _update_platform_runtime_status = GatewayShutdownMixin._update_platform_runtime_status
    _update_runtime_status = GatewayRunner._update_runtime_status
    adapters: dict[Platform, BasePlatformAdapter]
    async_session_store = GatewayRunner.async_session_store
    config = GatewayRunner.config
    delivery_router: DeliveryRouter
    hooks: ProfileHookRegistries
    session_store: SessionStore


class GatewayTurnMixinHost:
    """Members of the host class that ``GatewayTurnMixin`` uses."""

    _MAX_INTERRUPT_DEPTH = GatewayRunner._MAX_INTERRUPT_DEPTH
    _busy_interrupt_text = GatewayInboundTranscriptionMixin._busy_interrupt_text
    _defer_past_exhaustion_reset = GatewayBusySessionMixin._defer_past_exhaustion_reset
    _deliver_queued_first_response = GatewayNotificationsMixin._deliver_queued_first_response
    _draining: bool
    _fallback_baseline_model = GatewayAgentCacheMixin._fallback_baseline_model
    _follow_up_turn_scope = GatewayBusySessionMixin._follow_up_turn_scope
    _gateway_loop: Optional[asyncio.AbstractEventLoop]
    _goal_still_active_for_session = GatewayBusySessionMixin._goal_still_active_for_session
    _intake_adapter_for = GatewayAuthorizationMixin._intake_adapter_for
    _is_goal_continuation_event = GatewayBusySessionMixin._is_goal_continuation_event
    _is_intentional_model_switch = GatewayAgentCacheMixin._is_intentional_model_switch
    _merge_leftover_steer = GatewayBusySessionMixin._merge_leftover_steer
    _persist_prompt_pins = GatewayAgentCacheMixin._persist_prompt_pins
    _pinned_channel_inputs = GatewayAgentCacheMixin._pinned_channel_inputs
    _promote_queued_event = GatewayBusySessionMixin._promote_queued_event
    _release_running_agent_state = GatewayAgentCacheMixin._release_running_agent_state
    _requeue_at_depth_cap = GatewayBusySessionMixin._requeue_at_depth_cap
    _resolve_profile_home_for_source = GatewayRunner._resolve_profile_home_for_source
    _serving_channel_config = GatewayConfigLoadersMixin._serving_channel_config
    _should_emit_long_running_notification = GatewayShutdownMixin._should_emit_long_running_notification
    _status_action_label = GatewayRunner._status_action_label
    _take_wake_admitted_before_drain = GatewayBusySessionMixin._take_wake_admitted_before_drain
    _thread_metadata_for_target = GatewayRunner._thread_metadata_for_target
    _transcribe_and_echo_pending_voice = GatewayInboundTranscriptionMixin._transcribe_and_echo_pending_voice
    _update_runtime_status = GatewayRunner._update_runtime_status
    _voice_ack_guild_for = GatewayVoiceMixin._voice_ack_guild_for
    config = GatewayRunner.config


class GatewayAdapterLifecycleMixinHost:
    """Members of the host class that ``GatewayAdapterLifecycleMixin`` uses."""

    config: GatewayConfig
    adapters: dict[Platform, BasePlatformAdapter]
    session_store: SessionStore
    delivery_router: DeliveryRouter
    hooks: ProfileHookRegistries
    pairing_stores: dict[str, PairingStore]
    pairing_store: PairingStore
    _failed_platforms: dict[Platform, dict[str, Any]]
    _busy_text_mode: str
    _platform_lock_takeover_on_start: bool
    _SUPERVISED_HEALTHY_SECS: int
    _MAX_SUPERVISED_RESTARTS: int
    _MAX_SLOW_WATCHER_RESPAWNS: int
    _RECONNECT_WATCHER_SLOW_RETRY_SECS: int

    def _park_last_fatal_platform(self, adapter) -> bool: ...

    def _note_served_profiles(self, profile_homes) -> None: ...

    def _note_profile_installs(self, profile_name: str, installed) -> None: ...

    def _note_secondary_build(self, profile_name: str, platform, build_print: BuildPrint) -> None: ...

    def _is_user_authorized(self, source: SessionSource, *, allow_adapter_delegation: bool = True) -> bool: ...

    async def _handle_message(self, event: MessageEvent) -> Optional[str]: ...

    async def _handle_active_session_busy_message(self, event: MessageEvent, session_key: str) -> bool: ...

    async def stop(
        self, *, restart: bool = False, detached_restart: bool = False, service_restart: bool = False
    ) -> None: ...

    def _session_key_for_source(self, source: SessionSource) -> str: ...

    def _is_user_authorized_for_source(
        self, source: SessionSource, *, allow_adapter_delegation: bool = True) -> bool: ...

    async def _process_handoff(self, row: dict[str, Any], profile_name: Optional[str] = None) -> None: ...

    def _bind_voice_input_callback(self, adapter) -> None: ...

    def _subscribe_plugin_rewire(self, manager: Any, profile_name: Optional[str] = None,
                                 profile_home: Optional[Path] = None) -> None: ...

    _standalone_launch_scope = staticmethod(GatewayTurnMixin._standalone_launch_scope)

    def _secondary_build_print(self, profile_home: Path, platform, platform_config) -> BuildPrint: ...

    async def _retire_stale_profile_platforms(self, profile_name: str, profile_home: Path, current,
                                              claimed: dict) -> None: ...

    def _restore_secondary_completion_ledgers(self, profile_homes) -> None: ...

    def _snapshot_profile_busy_modes(self, profile_name: str, config: dict) -> None: ...

    def _recover_telegram_topic_thread_id(self, source: SessionSource) -> Optional[str]: ...

    async def _transfer_telegram_root_dm(self, source: SessionSource) -> Optional[tuple[str, bool]]: ...

    @staticmethod
    def _register_config_hooks(fail_fmt: str, *fail_args, level: int = ...) -> None: ...
