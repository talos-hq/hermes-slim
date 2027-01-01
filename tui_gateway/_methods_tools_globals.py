"""The server.py globals ``methods_tools`` uses (method_ctx.bind_module supplies them at runtime).

For the type checker only: nothing imports this module at runtime.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time

from .mcp_rpc_helpers import summarize_server as _mcp_summarize_server
from hermes_constants import get_process_hermes_home
from terminal_backends.local import hermes_subprocess_env
from tui_gateway.checkpoints import _resolve_checkpoint_hash
from tui_gateway.render import render_diff
from tui_gateway.user_messages import busy_message
from utils import is_truthy_value
from .agent_callbacks import _cfg_max_turns, _reset_session_agent
from .agent_factory import (
    _load_disabled_toolsets,
    _load_enabled_toolsets,
    _load_tool_progress_mode,
    _resolve_agent_platform,
    _resolve_model,
    _resolve_session_platform,
)
from .compute_host_bridge import _get_compute_host_supervisor, _session_uses_compute_host
from .methods_browser import _browser_connect, _browser_disconnect, _resolve_browser_cdp_url
from .methods_session_control import _SESSION_CONTROL_SLASHES, _publish_session_control_snapshot
from .methods_shared_metrics import _tui_model_friction
from .methods_slash import (
    _compress_live_with_feedback,
    _compute_host_slash,
    _live_slash_command_output,
    _mirror_slash_side_effects,
)
from .methods_tools_plugin_commands import _dispatch_plugin_in_profile_scope
from .methods_tools_plugin_servers import _plugin_server_rows, _plugin_tool_ownership
from .methods_tools_processes import _session_process_keys, _session_processes
from .model_switch import _apply_model_switch, _session_profile_runtime_scope
from .server import (
    ProfileUnavailableError,
    _MCP_RELOAD_MAX_PASSES,
    _PENDING_INPUT_COMMANDS,
    _WORKER_BLOCKED_COMMANDS,
    _active_config_path,
    _clear_session_context,
    _cli_exec_blocked,
    _compute_mcp_rev,
    _db_unavailable_error,
    _emit,
    _err,
    _finish_reload,
    _load_cfg,
    _mcp_reload_lock,
    _methods,
    _ok,
    _profile_db,
    _profile_home,
    _resolve_name,
    _session_info,
    _sessions,
    _sessions_lock,
    _set_session_context,
    _write_config_key,
)
from .session_compression import CompressionBusy
from .session_history import _skill_scaffold_projection
from .session_lifecycle import SessionNotOwned, _attach_worker, _session_not_owned_err, _transcript_claim
from .session_registry import (
    _bind_build_profile_scopes,
    _release_build_profile_scopes,
    _sess,
    _sess_nowait,
    _with_checkpoints,
)
from .session_workdir import (
    _completion_cwd,
    _history_without_ephemeral_scaffolding,
    _rewind_active_session_history,
    _session_cwd,
    _session_source,
)
from .slash_worker_client import _SlashWorker
from .store_handles import _persistence_for

__all__ = [
    "_MCP_RELOAD_MAX_PASSES",
    "_PENDING_INPUT_COMMANDS",
    "_SESSION_CONTROL_SLASHES",
    "_WORKER_BLOCKED_COMMANDS",
    "CompressionBusy",
    "ProfileUnavailableError",
    "SessionNotOwned",
    "_SlashWorker",
    "_active_config_path",
    "_apply_model_switch",
    "_attach_worker",
    "_bind_build_profile_scopes",
    "_browser_connect",
    "_browser_disconnect",
    "_cfg_max_turns",
    "_clear_session_context",
    "_cli_exec_blocked",
    "_completion_cwd",
    "_compress_live_with_feedback",
    "_compute_host_slash",
    "_compute_mcp_rev",
    "_db_unavailable_error",
    "_dispatch_plugin_in_profile_scope",
    "_emit",
    "_err",
    "_finish_reload",
    "_get_compute_host_supervisor",
    "_history_without_ephemeral_scaffolding",
    "_live_slash_command_output",
    "_load_cfg",
    "_load_disabled_toolsets",
    "_load_enabled_toolsets",
    "_load_tool_progress_mode",
    "_mcp_reload_lock",
    "_mcp_summarize_server",
    "_methods",
    "_mirror_slash_side_effects",
    "_ok",
    "_persistence_for",
    "_plugin_server_rows",
    "_plugin_tool_ownership",
    "_profile_db",
    "_profile_home",
    "_publish_session_control_snapshot",
    "_release_build_profile_scopes",
    "_reset_session_agent",
    "_resolve_agent_platform",
    "_resolve_browser_cdp_url",
    "_resolve_checkpoint_hash",
    "_resolve_model",
    "_resolve_name",
    "_resolve_session_platform",
    "_rewind_active_session_history",
    "_sess",
    "_sess_nowait",
    "_session_cwd",
    "_session_info",
    "_session_not_owned_err",
    "_session_process_keys",
    "_session_processes",
    "_session_profile_runtime_scope",
    "_session_source",
    "_session_uses_compute_host",
    "_sessions",
    "_sessions_lock",
    "_set_session_context",
    "_skill_scaffold_projection",
    "_transcript_claim",
    "_tui_model_friction",
    "_with_checkpoints",
    "_write_config_key",
    "busy_message",
    "get_process_hermes_home",
    "hermes_subprocess_env",
    "is_truthy_value",
    "json",
    "os",
    "render_diff",
    "subprocess",
    "threading",
    "time",
]
