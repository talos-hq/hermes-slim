"""``hermes desktop`` (alias ``gui``) subcommand parser."""

from __future__ import annotations

from typing import Callable


def build_gui_parser(subparsers, *, cmd_gui: Callable) -> None:
    """Attach the ``desktop`` subcommand to ``subparsers``."""
    gui_parser = subparsers.add_parser(
        "desktop", aliases=["gui"], help="Build and launch the native desktop app",
        description="Launch Hermes Desktop, the native app in apps/desktop-native. A prebuilt "
            "`hermes-desktop` beside the install is used as it is; otherwise the checkout's "
            "release build is used, and rebuilt with `soldr cargo build --release --locked` "
            "when its sources are newer.")
    gui_parser.add_argument(
        "--build-only", action="store_true",
        help="Make sure the desktop binary exists and is current, but do not launch it")
    gui_parser.add_argument(
        "--cwd",
        help="Initial project directory for Desktop chat sessions (sets HERMES_DESKTOP_CWD)")
    build = gui_parser.add_mutually_exclusive_group()
    build.add_argument(
        "--skip-build", action="store_true",
        help="Never build: launch the existing binary, or fail when there is none")
    build.add_argument(
        "--force-build", action="store_true",
        help="Run the soldr build even when the existing binary is current")
    gui_parser.set_defaults(func=cmd_gui)
