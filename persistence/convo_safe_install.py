"""Supported wheel installation and verification self-check for ``convo-safe`` (#209)."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from hermes_cli._startup_fast import project_root_str

logger = logging.getLogger(__name__)

DEFAULT_CONVO_SAFE_SPEC = "convo-safe>=0.2.0"

_PROBE_CODE = """
import json
result = {"installed": False, "has_one_way": False, "has_keybox_replay": False, "version": None}
try:
    import convo_safe
    result["installed"] = True
    result["version"] = getattr(convo_safe, "__version__", None)
    result["has_one_way"] = callable(getattr(convo_safe, "redact_one_way", None)) and callable(
        getattr(convo_safe, "redact_json_one_way", None)
    )
    try:
        from convo_safe.replay import open_bound_replay
        result["has_keybox_replay"] = callable(open_bound_replay)
    except ImportError:
        pass
except ImportError:
    pass
print(json.dumps(result))
"""


@dataclass(frozen=True)
class ConvoSafeInstallResult:
    ok: bool
    python: str
    spec: str
    installed: bool
    has_one_way: bool
    has_keybox_replay: bool
    version: Optional[str] = None
    error: Optional[str] = None


def resolve_target_python(python_executable: Optional[str] = None) -> str:
    """Resolve the active Hermes Python interpreter (PM-selected venv when active, else sys.executable)."""
    if python_executable:
        return python_executable
    repo_root = Path(project_root_str())
    try:
        from pm.environments import project_python, running_from_selected_environment

        if running_from_selected_environment(repo_root):
            candidate = project_python(repo_root)
            if candidate.exists():
                return str(candidate)
    except (ImportError, OSError, RuntimeError) as exc:
        logger.debug("Falling back to sys.executable for convo-safe install: %s", exc)
    return sys.executable


def probe_convo_safe(python_executable: Optional[str] = None) -> dict[str, object]:
    """Verify ``convo_safe`` capabilities inside *python_executable* (default: active Hermes interpreter)."""
    exe = resolve_target_python(python_executable)
    proc = subprocess.run(
        [exe, "-c", _PROBE_CODE],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {
            "installed": False,
            "has_one_way": False,
            "has_keybox_replay": False,
            "version": None,
            "error": (proc.stderr or proc.stdout).strip() or f"probe exited {proc.returncode}",
        }
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _install_command(python_executable: str, spec: str) -> list[str]:
    uv = shutil.which("uv")
    if uv:
        # --no-config avoids inheriting Hermes's repo [tool.uv] exclude-newer cutoff when a user
        # explicitly installs a freshly published convo-safe wheel; --refresh-package bypasses stale index cache.
        return [
            uv,
            "pip",
            "install",
            "--no-config",
            "--refresh-package",
            "convo-safe",
            "--python",
            python_executable,
            spec,
        ]
    return [python_executable, "-m", "pip", "install", "--upgrade", spec]


def install_convo_safe_wheel(
    wheel: Optional[str] = None,
    *,
    python_executable: Optional[str] = None,
    check_only: bool = False,
) -> ConvoSafeInstallResult:
    """Install a ``convo-safe`` wheel (local path, URL, or requirement) and verify its replay APIs."""
    exe = resolve_target_python(python_executable)
    spec = (wheel or DEFAULT_CONVO_SAFE_SPEC).strip()
    if wheel and not wheel.startswith(("http://", "https://")) and wheel.endswith(".whl"):
        wheel_path = Path(wheel).expanduser()
        if not wheel_path.is_file():
            return ConvoSafeInstallResult(
                ok=False,
                python=exe,
                spec=spec,
                installed=False,
                has_one_way=False,
                has_keybox_replay=False,
                error=f"wheel file not found: {wheel_path}",
            )
        spec = str(wheel_path.resolve())
    if not check_only:
        proc = subprocess.run(
            _install_command(exe, spec),
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        if proc.returncode != 0:
            return ConvoSafeInstallResult(
                ok=False,
                python=exe,
                spec=spec,
                installed=False,
                has_one_way=False,
                has_keybox_replay=False,
                error=(proc.stderr or proc.stdout).strip() or f"install exited {proc.returncode}",
            )
    probe = probe_convo_safe(exe)
    installed = bool(probe.get("installed"))
    has_one_way = bool(probe.get("has_one_way"))
    has_keybox = bool(probe.get("has_keybox_replay"))
    ok = installed and has_one_way and has_keybox
    error = probe.get("error")
    error = error if isinstance(error, str) else None
    if not ok and error is None:
        missing = []
        if not installed:
            missing.append("convo_safe package")
        if not has_one_way:
            missing.append("convo_safe.redact_one_way / redact_json_one_way")
        if not has_keybox:
            missing.append("convo_safe.replay.open_bound_replay")
        error = "installed wheel is missing required APIs: " + ", ".join(missing)
    version = probe.get("version")
    return ConvoSafeInstallResult(
        ok=ok,
        python=exe,
        spec=spec,
        installed=installed,
        has_one_way=has_one_way,
        has_keybox_replay=has_keybox,
        version=version if isinstance(version, str) else None,
        error=error,
    )
