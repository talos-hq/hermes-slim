"""Locate and build the native desktop app (the Rust crate in ``apps/desktop-native``).

The app is one executable, ``hermes-desktop``. ``hermes desktop`` takes the first of:

1. a prebuilt binary shipped in a bundle: ``<bundle>/bin/`` (beside the ``hermes`` launcher) or
   ``<bundle>/tools/hermes-desktop/``, where the install root is ``<bundle>/app``;
2. the checkout's own release build, ``apps/desktop-native/target/release/``, while no crate
   input is newer than it;
3. a fresh ``soldr cargo build --release --locked`` in the crate.

Lookup never builds; :func:`build_binary` is the only function here that starts a process.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from hermes_platform.resolver import locate_command

BINARY_STEM = "hermes-desktop"
CRATE_RELATIVE = Path("apps") / "desktop-native"
BUILD_ARGS = ("cargo", "build", "--release", "--locked")
# Crate folders that never change the compiled binary: cargo's output, the click-through
# harness and the reference screenshots.
_NON_INPUT_DIRS = frozenset({"target", "e2e", "docs"})


class DesktopBuildError(RuntimeError):
    """The native desktop app could not be built here."""


def binary_name(*, windows: bool | None = None) -> str:
    windows = sys.platform == "win32" if windows is None else windows
    return f"{BINARY_STEM}.exe" if windows else BINARY_STEM


def crate_dir(project_root: Path) -> Path:
    return Path(project_root) / CRATE_RELATIVE


def has_sources(project_root: Path) -> bool:
    return (crate_dir(project_root) / "Cargo.toml").is_file()


def _executable(path: Path) -> Path | None:
    return path if path.is_file() and os.access(path, os.X_OK) else None


def prebuilt_candidates(project_root: Path) -> tuple[Path, ...]:
    """Where a packager puts the binary: beside the launcher of a bundle whose ``app/`` (or checkout)
    is *project_root*. Empty when the parent folder holds no ``bin/hermes`` launcher, so a developer's
    checkout never picks up a stray ``../bin/hermes-desktop``."""
    beside = Path(project_root).parent
    if not any((beside / "bin" / launcher).is_file() for launcher in ("hermes", "hermes.cmd")):
        return ()
    name = binary_name()
    return (beside / "bin" / name, beside / "tools" / BINARY_STEM / name)


def prebuilt_binary(project_root: Path) -> Path | None:
    return next((found for path in prebuilt_candidates(project_root) if (found := _executable(path))), None)


def built_binary_path(project_root: Path) -> Path:
    return crate_dir(project_root) / "target" / "release" / binary_name()


def built_binary(project_root: Path) -> Path | None:
    """The checkout's release build, however old."""
    return _executable(built_binary_path(project_root))


def _newest_input_mtime(crate: Path) -> float:
    newest = 0.0
    for current, dirs, files in os.walk(crate):
        if Path(current) == crate:
            dirs[:] = [name for name in dirs if name not in _NON_INPUT_DIRS]
        for name in files:
            try:
                newest = max(newest, (Path(current) / name).stat().st_mtime)
            except OSError:
                continue
    return newest


def built_binary_fresh(project_root: Path) -> bool:
    """Whether the release build is at least as new as every crate input.

    Modification times, not content: a branch switch that touches the crate rebuilds, and cargo
    then decides how much work that really is.
    """
    binary = built_binary(project_root)
    if binary is None:
        return False
    return binary.stat().st_mtime >= _newest_input_mtime(crate_dir(project_root))


def launchable_binary(project_root: Path) -> Path | None:
    """A binary that can start without building anything, or None."""
    return prebuilt_binary(project_root) or built_binary(project_root)


def soldr_command() -> tuple[str, ...]:
    """``soldr`` as an argv prefix; empty when it is not installed."""
    return locate_command("soldr").command


def _run(command: Sequence[str], *, cwd: Path) -> None:
    subprocess.run(command, cwd=cwd, check=True)  # health: allow HX006 -- a cold cargo build has no useful bound; the user watches it and can interrupt


def build_binary(project_root: Path, *, run: Callable[..., object] = _run) -> Path:
    """Compile the crate with ``soldr`` and return the release binary.

    ``run(command, cwd=crate)`` executes the build and raises ``CalledProcessError`` when it
    fails; an update passes one that keeps the build in the checkout's custody.
    """
    crate = crate_dir(project_root)
    if not has_sources(project_root):
        raise DesktopBuildError(f"no native desktop sources at {crate}")
    soldr = soldr_command()
    if not soldr:
        raise DesktopBuildError("soldr is not installed")
    command = [*soldr, *BUILD_ARGS]
    print(f"→ Building Hermes Desktop: {' '.join(command)} (in {crate})")
    try:
        run(command, cwd=crate)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise DesktopBuildError(f"{' '.join(command)} failed: {exc}") from exc
    binary = built_binary(project_root)
    if binary is None:
        raise DesktopBuildError(f"the build finished but left no {built_binary_path(project_root)}")
    return binary
