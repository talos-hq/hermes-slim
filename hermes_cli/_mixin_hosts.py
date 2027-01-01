"""Members the host classes provide to mixins whose files have no room to declare them.

For the type checker only: nothing imports this module at runtime.
"""
from __future__ import annotations

from cli import HermesCLI
from hermes_cli.cli_init_mixin import CLIInitMixin
from hermes_cli.cli_loops_mixin import CLILoopsMixin
from hermes_cli.cli_modal_mixin import CLIModalMixin
from hermes_cli.cli_model_switch_mixin import CLIModelSwitchMixin
from hermes_cli.cli_status_bar_mixin import CLIStatusBarMixin
from hermes_cli.cli_stream_mixin import CLIStreamMixin
from hermes_cli.cli_terminal_mixin import CLITerminalMixin
from hermes_cli.cli_voice_mixin import CLIVoiceMixin
from hermes_cli.prompt_stash import PromptStash
from pathlib import Path
from typing import Any, Optional


class CLITuiMixinHost:
    """Members of the host class that ``CLITuiMixin`` uses."""

    _agent_spacer_height = CLIStatusBarMixin._agent_spacer_height
    _app = HermesCLI._app
    _cancel_secret_capture = CLIModalMixin._cancel_secret_capture
    _clarify_batch_enter = CLIModalMixin._clarify_batch_enter
    _clarify_batch_lock = CLIModalMixin._clarify_batch_lock
    _clarify_batch_set_active = CLIModalMixin._clarify_batch_set_active
    _clear_active_overlays_for_interrupt = CLIModalMixin._clear_active_overlays_for_interrupt
    _close_command_palette = CLIModalMixin._close_command_palette
    _close_model_picker = CLIModelSwitchMixin._close_model_picker
    _command_palette_state: Optional[dict[str, Any]]
    _command_palette_visible_entries = CLIModalMixin._command_palette_visible_entries
    _command_spinner_frame = CLIStreamMixin._command_spinner_frame
    _connection_active_field_is_secret = CLIModalMixin._connection_active_field_is_secret
    _connection_cancel = CLIModalMixin._connection_cancel
    _connection_render_lines = CLIModalMixin._connection_render_lines
    _connection_set_field = CLIModalMixin._connection_set_field
    _connection_submit = CLIModalMixin._connection_submit
    _connection_sync_input_buffer = CLIModalMixin._connection_sync_input_buffer
    _filter_model_picker_entries = CLIModelSwitchMixin._filter_model_picker_entries
    _force_full_redraw = CLITerminalMixin._force_full_redraw
    _gateway_queue_store = CLILoopsMixin._gateway_queue_store
    _get_status_bar_fragments = CLIStatusBarMixin._get_status_bar_fragments
    _get_tui_terminal_width = CLIStatusBarMixin._get_tui_terminal_width
    _get_voice_status_fragments = CLIStatusBarMixin._get_voice_status_fragments
    _handle_approval_selection = CLIModalMixin._handle_approval_selection
    _handle_command_palette_selection = CLIModalMixin._handle_command_palette_selection
    _handle_model_picker_selection = CLIModelSwitchMixin._handle_model_picker_selection
    _history_file: Path
    _inline_pastes = CLIModalMixin._inline_pastes
    _install_tool_callbacks = HermesCLI._install_tool_callbacks
    _invalidate = CLITerminalMixin._invalidate
    _maybe_start_wake_word = CLIVoiceMixin._maybe_start_wake_word
    _model_picker_state: Optional[dict[str, Any]]
    _normalize_slash_confirm_choice = CLIModalMixin._normalize_slash_confirm_choice
    _open_command_palette = CLIModalMixin._open_command_palette
    _open_external_editor = CLIModalMixin._open_external_editor
    _paint_now = CLITerminalMixin._paint_now
    _pet_fragments = CLIStatusBarMixin._pet_fragments
    _pet_widget_height = CLIStatusBarMixin._pet_widget_height
    _prompt_stash: PromptStash
    _queue_enqueue = CLILoopsMixin._queue_enqueue
    _recover_terminal_input_modes = CLITerminalMixin._recover_terminal_input_modes
    _render_spinner_text = CLIStatusBarMixin._render_spinner_text
    _render_stash_panel = CLIStatusBarMixin._render_stash_panel
    _schedule_focus_regain_redraw = CLITerminalMixin._schedule_focus_regain_redraw
    _spinner_widget_height = CLIStatusBarMixin._spinner_widget_height
    _status_bar_visible: bool
    _submit_secret_response = CLIModalMixin._submit_secret_response
    _submit_slash_confirm_response = CLIModalMixin._submit_slash_confirm_response
    _try_attach_clipboard_image = CLITerminalMixin._try_attach_clipboard_image
    _use_minimal_tui_chrome = CLIStatusBarMixin._use_minimal_tui_chrome
    _voice_record_key_label = CLIStatusBarMixin._voice_record_key_label
    _voice_start_recording = CLIVoiceMixin._voice_start_recording
    _voice_stop_and_transcribe = CLIVoiceMixin._voice_stop_and_transcribe
    agent: Optional[Any]
    busy_input_mode: str
    config: dict[str, Any]
    reasoning_config: Optional[dict[str, Any]]
    set_voice_record_key_cache = CLIStatusBarMixin.set_voice_record_key_cache
