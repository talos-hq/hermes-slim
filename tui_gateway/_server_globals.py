"""The names ``method_ctx.bind_module`` adds to ``server.py`` at runtime.

For the type checker only: nothing imports this module at runtime.
"""
from __future__ import annotations

from .agent_factory import _load_approval_mode, _load_enabled_toolsets, _resolve_model, _resolve_session_platform, _scoped_session_provider
from .change_watcher import _ensure_skin_watcher, _skin_home_for
from .compute_host_bridge import _metadata_mirror
from .methods_complete import _path_completion_items
from .methods_display_watch import _ensure_lease_watcher
from .methods_onboarding import _run_state, begin_local_desktop_boot
from .methods_prompt import _consume_typed_stop_phrase, _reopen_if_finalized
from .methods_tools import _container_checkpoint_refusal
from .methods_voice import _release_gateway_wake_owner, _release_wake_for_transport
from .model_switch import _session_default_route, _session_profile_runtime_scope
from .plugin_inject import install_tui_message_injector
from .prompt_turn import _run_prompt_submit
from .rpc_dispatch import dispatch
from .session_history import _clear_inflight_turn, _history_to_messages, _start_inflight_turn
from .session_lifecycle import (_attach_worker, _close_session_by_id, _close_sessions_for_transport,
                                _finalize_session, _install_borrowed_lease)
from .session_reaper import (_flush_sessions_before_exit, _reap_idle_sessions, _schedule_startup_orphan_sweep,
                             _start_backend_heartbeat_refresher, _start_cache_expiry_compactor,
                             _stop_turns_before_exit)
from .session_registry import _session_live_title, _with_checkpoints
from .session_transports import (_session_answering_clients, _session_client_answers_requests,
                                 _session_transport_contains)
from .session_workdir import (_display_session_cwd, _effective_terminal_backend, _ensure_session_db_row,
                              _host_cwd_is_terminal_cwd, _is_other_profiles_cwd, _is_remote_launch_cwd,
                              _persist_branch_seed, _persist_session_cwd_and_schedule_git_meta,
                              _resumable_stored_cwd, _session_cwd, _session_db, _session_source,
                              _submit_row_target_key)
from .slash_worker_client import _SlashWorker
from .store_handles import _bootstrap_served_profile_store, _persistence_for

__all__ = [
    "_SlashWorker",
    "_attach_worker",
    "_bootstrap_served_profile_store",
    "_clear_inflight_turn",
    "_close_session_by_id",
    "_close_sessions_for_transport",
    "_consume_typed_stop_phrase",
    "_container_checkpoint_refusal",
    "_display_session_cwd",
    "_effective_terminal_backend",
    "_ensure_lease_watcher",
    "_ensure_session_db_row",
    "_ensure_skin_watcher",
    "_finalize_session",
    "_flush_sessions_before_exit",
    "_history_to_messages",
    "_host_cwd_is_terminal_cwd",
    "_install_borrowed_lease",
    "_is_other_profiles_cwd",
    "_is_remote_launch_cwd",
    "_load_approval_mode",
    "_load_enabled_toolsets",
    "_metadata_mirror",
    "_path_completion_items",
    "_persist_branch_seed",
    "_persist_session_cwd_and_schedule_git_meta",
    "_persistence_for",
    "_reap_idle_sessions",
    "_release_gateway_wake_owner",
    "_release_wake_for_transport",
    "_reopen_if_finalized",
    "_resolve_model",
    "_resolve_session_platform",
    "_resumable_stored_cwd",
    "_run_prompt_submit",
    "_run_state",
    "_schedule_startup_orphan_sweep",
    "_scoped_session_provider",
    "_session_answering_clients",
    "_session_client_answers_requests",
    "_session_cwd",
    "_session_db",
    "_session_default_route",
    "_session_live_title",
    "_session_profile_runtime_scope",
    "_session_source",
    "_session_transport_contains",
    "_skin_home_for",
    "_start_backend_heartbeat_refresher",
    "_start_cache_expiry_compactor",
    "_start_inflight_turn",
    "_stop_turns_before_exit",
    "_submit_row_target_key",
    "_with_checkpoints",
    "begin_local_desktop_boot",
    "dispatch",
    "install_tui_message_injector",
]
