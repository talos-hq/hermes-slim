"""``hermes desktop`` (alias ``gui``): start the native desktop app.

The app is the Rust binary ``hermes-desktop`` (``apps/desktop-native``); where it comes from is
:mod:`hermes_cli.desktop_native`'s question. This module decides whether to build, composes the
environment the app reads to find its backend, and hands over the terminal.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import subprocess
import sys
from pathlib import Path

from hermes_cli import desktop_native
from hermes_cli._subprocess_compat import popen_detached
from hermes_cli.config import get_project_root
from hermes_cli.linux_desktop_entry import install_desktop_entry, is_supported, launched_from_shell
from hermes_cli.relaunch import resolve_hermes_bin

# What the app reads to reach its backend. A value already in the environment wins: a Slim
# bundle's launcher and the Nix wrapper pin their own runtime there.
HERMES_ENV = "HERMES_DESKTOP_HERMES"
PYTHON_ENV = "HERMES_DESKTOP_PYTHON"
CWD_ENV = "HERMES_DESKTOP_CWD"

_BUILD_IT = (
    "  Install soldr (`pip install soldr`) and re-run `hermes desktop`: it runs\n"
    "  `soldr cargo build --release --locked` in apps/desktop-native."
)


def desktop_launch_env(args: argparse.Namespace) -> dict[str, str]:
    """The app's environment: this process's, plus where its backend lives.

    Without a ``hermes`` executable to name (a ``python -m hermes_cli.main`` run), ``HERMES_ENV``
    stays unset and the app starts ``$HERMES_DESKTOP_PYTHON -m hermes_cli.main`` instead.
    """
    env = dict(os.environ)
    if not env.get(HERMES_ENV) and (hermes := resolve_hermes_bin()):
        env[HERMES_ENV] = hermes
    if not env.get(PYTHON_ENV):
        env[PYTHON_ENV] = sys.executable
    cwd = getattr(args, "cwd", None)
    env[CWD_ENV] = str(Path(cwd).expanduser().resolve()) if cwd else os.getcwd()
    return env


def _explicit_profile_args() -> list[str]:
    """``--profile <name>`` for the app when ``-p``/``--profile`` was on argv.

    Explicit flag only. A bare `hermes desktop` must not forward the sticky CLI
    profile — the app would persist it over the stored desktop one.
    """
    from hermes_cli.main import explicit_cli_profile

    profile = explicit_cli_profile()
    return ["--profile", profile] if profile else []


def _missing_app_error(project_root: Path, lead: str) -> SystemExit:
    print(f"✗ {lead}")
    if desktop_native.has_sources(project_root):
        print(_BUILD_IT)
    if candidates := desktop_native.prebuilt_candidates(project_root):
        print(f"  A prebuilt `{desktop_native.binary_name()}` in {candidates[0].parent} is used as it is.")
    return SystemExit(1)


def resolve_desktop_binary(project_root: Path, *, skip_build: bool = False, force_build: bool = False) -> Path:
    """The binary to launch, building it when the checkout's copy is missing or stale.

    Exits with what to do next when there is no binary and none can be built.
    """
    if force_build:
        return _build(project_root)
    if prebuilt := desktop_native.prebuilt_binary(project_root):
        return prebuilt
    built = desktop_native.built_binary(project_root)
    if skip_build:
        if built is None:
            raise _missing_app_error(
                project_root,
                f"--skip-build was passed but no desktop binary exists at {desktop_native.built_binary_path(project_root)}")
        print(f"→ Skipping the desktop build (--skip-build); using {built}")
        return built
    if built is not None and desktop_native.built_binary_fresh(project_root):
        return built
    if built is not None and not desktop_native.soldr_command():
        print(f"⚠ {built} is older than its sources and soldr is not installed; launching it as it is.")
        return built
    return _build(project_root)


def _build(project_root: Path) -> Path:
    if not desktop_native.has_sources(project_root):
        raise _missing_app_error(
            project_root, f"This install ships no desktop sources ({desktop_native.crate_dir(project_root)}).")
    if not desktop_native.soldr_command():
        raise _missing_app_error(project_root, "Hermes Desktop is not built yet and soldr is not installed.")
    try:
        return desktop_native.build_binary(project_root)
    except desktop_native.DesktopBuildError as exc:
        print(f"✗ Desktop build failed: {exc}")
        raise SystemExit(1) from exc


def _register_linux_desktop_entry(project_root: Path) -> None:
    """Install the XDG desktop entry (Linux/BSD, best-effort); ``hermes uninstall --gui`` removes it.

    An app-grid launch already came from that entry, and rewriting it while the shell still has
    the app in STARTING can take the session down (#111906), so such a launch leaves it alone.
    """
    if not is_supported() or launched_from_shell():
        return
    try:
        entry = install_desktop_entry(project_root)
    except Exception as exc:  # health: allow BLE001 -- launcher plumbing must never block a launch
        print(f"⚠ Could not install the desktop launcher entry: {exc}")
        return
    if entry:
        print(f"✓ Desktop launcher entry installed: {entry}")


def cmd_gui(args: argparse.Namespace) -> None:
    """Build (when needed) and launch the native desktop app."""
    project_root = get_project_root()
    with contextlib.suppress(Exception):
        from hermes_logging import setup_logging

        setup_logging(mode="gui")

    binary = resolve_desktop_binary(
        project_root, skip_build=getattr(args, "skip_build", False), force_build=getattr(args, "force_build", False))
    _register_linux_desktop_entry(project_root)
    if getattr(args, "build_only", False):
        print(f"✓ Hermes Desktop is ready: {binary} (not launching; --build-only)")
        return

    command = [str(binary), *_explicit_profile_args()]
    env = desktop_launch_env(args)
    if sys.platform == "win32":
        # A console-inheriting child dies with the launching shell (#58275).
        # detached-spawn: ok — the Desktop launch outlives the shell that started it
        popen_detached(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, close_fds=True)
        print("✓ Hermes Desktop launched in a detached window; you can close this shell.")
        sys.exit(0)
    print(f"→ Launching Hermes Desktop: {' '.join(command)}")
    try:
        result = subprocess.run(command, env=env, check=False)  # health: allow HX006 -- the app runs until the user closes it
    except KeyboardInterrupt:
        # Ctrl-C in the launching terminal is the user closing the app, not a crash (#59848).
        print("\n✓ Hermes Desktop closed.")
        sys.exit(0)
    sys.exit(result.returncode)
