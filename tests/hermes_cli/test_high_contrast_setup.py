"""High-contrast accessibility contracts for CLI colors, setup output, and curses pickers."""
import re
import sys
from types import SimpleNamespace

import pytest

from hermes_cli import cli_output, colors, curses_ui, setup

_DARK_SGR_RE = re.compile(r"\x1b\[(?:0;)?(?:2|3[0-7])m")
_BRIGHT_WHITE_CODES = ("\x1b[97m", "\x1b[1;97m")


def _enable_tty_color(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(colors.sys.stdout, "isatty", lambda: True)


def test_colors_palette_uses_bright_high_contrast_codes_and_respects_no_color(monkeypatch):
    _enable_tty_color(monkeypatch)
    for attr in ("WHITE", "BRIGHT_WHITE", "DIM", "RED", "GREEN", "YELLOW", "BLUE", "MAGENTA", "CYAN"):
        rendered = colors.color("sample", getattr(colors.Colors, attr))
        assert "\x1b[" in rendered, attr
        assert not _DARK_SGR_RE.search(rendered), f"{attr} emitted dim/dark SGR: {rendered!r}"
    assert colors.color("body", colors.Colors.WHITE).startswith("\x1b[97m")
    assert colors.color("title", colors.Colors.BRIGHT_WHITE).startswith("\x1b[1;97m")
    assert colors.color("hint", colors.Colors.DIM).startswith("\x1b[97m")

    monkeypatch.setenv("NO_COLOR", "1")
    assert colors.color("plain", colors.Colors.BRIGHT_WHITE) == "plain"


def test_cli_output_and_setup_banners_render_full_white_without_dim(monkeypatch, capsys):
    _enable_tty_color(monkeypatch)
    cli_output.print_info("Follow these instructions")
    cli_output.print_header("Step 1")
    cli_output.print_success("Configured")
    cli_output.print_warning("Check this")
    cli_output.print_error("Failed")
    setup._print_banner("│  Hermes Setup  │")
    setup.print_noninteractive_setup_guidance("No TTY")

    out = capsys.readouterr().out
    assert not _DARK_SGR_RE.search(out), f"dim/dark SGR found in setup output: {out!r}"
    assert any(code in out for code in _BRIGHT_WHITE_CODES)
    assert "\x1b[97m  Follow these instructions\x1b[0m" in out
    assert "\x1b[1;97m┌" in out


def test_curses_menus_use_bright_full_white_and_never_emit_dim(monkeypatch):
    initialized_pairs = {}
    recorded_attrs = []

    class _ColorScreen:
        def __init__(self, keys):
            self._keys = iter(keys)

        def clear(self):
            pass

        def getmaxyx(self):
            return 24, 100

        def addnstr(self, y, x, text, n, attr):
            recorded_attrs.append((text[:n], attr))

        def refresh(self):
            pass

        def getch(self):
            return next(self._keys)

        def timeout(self, _ms):
            pass

    def _init_pair(pair_id, fg, bg):
        initialized_pairs[pair_id] = (fg, bg)

    fake_curses = SimpleNamespace(
        error=type("CursesError", (Exception,), {}),
        A_NORMAL=0, A_BOLD=1 << 0, A_DIM=1 << 1,
        COLORS=256,
        COLOR_GREEN=2, COLOR_YELLOW=3, COLOR_WHITE=7, COLOR_RED=1, COLOR_CYAN=6,
        KEY_UP=259, KEY_DOWN=258, KEY_LEFT=260, KEY_ENTER=343, KEY_BACKSPACE=263,
        has_colors=lambda: True,
        start_color=lambda: None,
        use_default_colors=lambda: None,
        init_pair=_init_pair,
        color_pair=lambda pair_id: pair_id << 8,
        curs_set=lambda _value: None,
        wrapper=lambda draw: draw(_ColorScreen([ord("/"), ord("z"), ord("z"), 27, -1, 10])),
    )
    monkeypatch.setitem(sys.modules, "curses", fake_curses)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(curses_ui, "flush_stdin", lambda: None)

    choice = curses_ui.curses_radiolist(
        "Select provider:",
        ["OpenRouter", [("Model", None), ("  · note", "dim")]],
        selected=0,
        description="★ Featured  [|||||     ]",
        searchable=True,
        headings={0: "Recommended"},
    )
    assert choice == 0
    # Pair 3 must be bright white (15), never dark gray (8).
    assert initialized_pairs[3] == (15, -1)
    assert initialized_pairs[1] == (10, -1)
    assert initialized_pairs[2] == (11, -1)
    assert initialized_pairs[4] == (9, -1)
    assert initialized_pairs[5] == (14, -1)
    assert recorded_attrs
    for text, attr in recorded_attrs:
        assert not (attr & fake_curses.A_DIM), f"A_DIM used for {text!r}"

    recorded_attrs.clear()
    fake_curses.wrapper = lambda draw: draw(_ColorScreen([10]))
    selected = curses_ui.curses_checklist(
        "Select tools:", ["Web", "Terminal"], {0}, status_fn=lambda chosen: f"{len(chosen)} enabled",
    )
    assert selected == {0}
    for text, attr in recorded_attrs:
        assert not (attr & fake_curses.A_DIM), f"A_DIM used for checklist text {text!r}"


def test_curses_numbered_fallbacks_render_high_contrast_without_dim(monkeypatch, capsys):
    _enable_tty_color(monkeypatch)
    seen_prompts = []

    def _fake_choice(prompt_text):
        seen_prompts.append(prompt_text)

    monkeypatch.setattr(curses_ui, "_read_numbered_choice", _fake_choice)
    assert curses_ui._radio_numbered_fallback(
        "Pick one", ["Alpha", [("Beta", None), (" note", "dim")]], 0, -1, headings={0: "Group"},
    ) == 0
    assert curses_ui._numbered_fallback("Toggle", ["One", "Two"], {0}, {0}, status_fn=lambda _: "1 chosen") == {0}

    out = capsys.readouterr().out + "".join(seen_prompts)
    assert not _DARK_SGR_RE.search(out), f"dim/dark SGR in numbered fallback: {out!r}"
    assert "\x1b[1;97m" in out
    assert "\x1b[97m" in out
