"""Verify scripts/install.sh emits high-contrast full-white ANSI on a TTY and plain text under NO_COLOR."""
import os
from pathlib import Path
import pty
import re
import shlex
import subprocess

import pytest

pytestmark = pytest.mark.platforms("posix")
INSTALL_SH = Path(__file__).resolve().parents[3] / "scripts" / "install.sh"
_DARK_SGR_RE = re.compile(r"\x1b\[(?:0;)?(?:2|3[0-7])m")


def _run_on_pty(tmp_path: Path, body: str, *, extra_env: dict[str, str] | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("CI", "GITHUB_ACTIONS", "NO_COLOR")}
    env.update(HOME=str(tmp_path), HERMES_HOME=str(tmp_path / "home"), TERM="xterm-256color")
    if extra_env:
        env.update(extra_env)
    script = f"source {shlex.quote(INSTALL_SH.as_posix())} --manifest\n{body}\n"
    controller, terminal = pty.openpty()
    proc = subprocess.Popen(
        ["bash", "-c", script], stdin=terminal, stdout=terminal, stderr=terminal, env=env, close_fds=True,
    )
    os.close(terminal)
    chunks = []
    while True:
        try:
            chunk = os.read(controller, 4096)
        except OSError:
            break
        if not chunk:
            break
        chunks.append(chunk)
    os.close(controller)
    assert proc.wait(timeout=30) == 0
    return b"".join(chunks).decode("utf-8", "replace")


def test_install_sh_uses_bright_high_contrast_white_on_tty(tmp_path):
    raw = _run_on_pty(
        tmp_path,
        "\n".join([
            "print_banner",
            "log 'Installing dependencies'",
            "log_success 'Installed'",
            "log_warn 'Optional step skipped'",
            "log_error 'Something failed'",
            "status_line 'Working' 80",
        ]),
    )
    assert "\x1b[1;97m" in raw
    assert "\x1b[97m" in raw
    assert not _DARK_SGR_RE.search(raw), f"dim/dark ANSI found in installer output: {raw!r}"


def test_install_sh_respects_no_color_on_tty(tmp_path):
    raw = _run_on_pty(
        tmp_path,
        "print_banner\nlog 'Step'\nlog_success 'Done'\nlog_warn 'Note'\nlog_error 'Err'",
        extra_env={"NO_COLOR": "1"},
    )
    assert "\x1b[" not in raw
