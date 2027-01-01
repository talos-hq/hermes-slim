"""Attributes that code outside ``AIAgent``'s own body assigns to an agent.

For the type checker only: nothing imports this module at runtime. ``agent_init`` and the delegation
code set these on the instance, so the class body alone does not show them.
"""
from __future__ import annotations

import threading
import weakref
from collections.abc import Callable
from typing import Any

from agent.context_engine import ContextEngine
from agent.iteration_budget import IterationBudget
from agent.memory_manager import MemoryManager
from agent.tool_guardrails import ToolCallGuardrailController
from tools.todo_tool import TodoStore


class AIAgentState:
    """Set by ``agent_init.init_agent`` unless noted."""

    _active_children: list[Any]
    _active_children_lock: threading.Lock
    _api_call_count: int
    _api_max_retries: int
    _cached_system_prompt: str | None
    _cached_system_prompt_static: str | None
    _client_kwargs: dict[str, Any]
    _config_context_length: int | None
    _credential_pool: Any
    _current_tool: str | None
    _custom_providers: Any
    _delegate_depth: int
    _disable_streaming: bool
    _end_session_on_close: bool
    _execution_thread_id: int | None
    _memory_manager: MemoryManager | None
    _memory_nudge_interval: int
    _memory_write_origin: str
    _parent_session_id: str | None
    _session_init_model_config: dict[str, Any]
    _session_title_hint: str | None
    _skill_nudge_interval: int
    _todo_store: TodoStore
    _tool_guardrails: ToolCallGuardrailController
    _use_native_cache_layout: bool
    _use_prompt_caching: bool
    background_review_callback: Callable[..., Any] | None
    codex_responses_native_compaction: bool
    compression_enabled: bool
    compression_idle_compact_after_seconds: int
    compression_in_place: bool
    context_compressor: ContextEngine
    enabled_toolsets: list[str] | None
    iteration_budget: IterationBudget
    max_iterations: int
    thinking_callback: Callable[..., Any] | None
    tools: list[dict[str, Any]] | None
    valid_tool_names: set[str]

    # Set by a host (gateway, ACP, TUI, cron) after construction.
    _context_cwd_is_launch_artifact: bool
    _hermes_api_runtime: dict[str, Any]
    _oneshot_session: Any
    _process_owner_task_ids: set[str]
    daybreak: bool
    daybreak_surface: bool
    provider_route: Any

    # Set on a delegated child by agent/subagents/spawn.py.
    _delegate_context: str | None
    _delegate_images: Any
    _delegate_output_schema: Any
    _delegate_parent_ref: weakref.ref[Any] | None
    _delegate_profile_home: Any
    _delegate_resume: dict[str, Any]
    _delegate_role: str
    _delegate_route: Any
    _delegate_saved_tool_names: Any
    _delegation_id: str | None
    _inherited_cache_scope: Any
    _inherited_conversation_id: str | None
    _live_transcript_path: str
    _parent_subagent_id: str | None
    _progress_identity_ref: Any
    _subagent_id: str | None
