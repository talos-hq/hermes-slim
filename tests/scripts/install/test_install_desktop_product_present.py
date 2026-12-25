"""Installer repair/upgrade reruns rebuild a desktop app the checkout already built.

cargo's output lives inside the tree (``apps/desktop-native/target``), so an update makes the
binary stale instead of removing it: a plain rerun must select the desktop product again.
"""
from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
INSTALL_SH = ROOT / "scripts" / "install.sh"

pytestmark = pytest.mark.platforms("posix")


def _desktop_product_present(tmp_path: Path) -> int:
    env = dict(os.environ, HOME=tmp_path.as_posix(), HERMES_HOME=(tmp_path / "home").as_posix(),
               HERMES_INSTALL_DIR=(tmp_path / "install").as_posix())
    script = f"source {shlex.quote(INSTALL_SH.as_posix())} --manifest >/dev/null\ndesktop_product_present\n"
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30, check=False).returncode


def _release_dir(tmp_path: Path) -> Path:
    release = tmp_path / "install" / "apps" / "desktop-native" / "target" / "release"
    release.mkdir(parents=True)
    return release


def test_install_sh_detects_a_built_desktop_binary(tmp_path):
    binary = _release_dir(tmp_path) / "hermes-desktop"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    assert _desktop_product_present(tmp_path) == 0


def test_install_sh_ignores_a_build_directory_without_the_binary(tmp_path):
    (_release_dir(tmp_path) / "deps").mkdir()
    assert _desktop_product_present(tmp_path) != 0


def test_install_sh_ignores_a_checkout_that_never_built_the_app(tmp_path):
    (tmp_path / "install" / "apps" / "desktop-native").mkdir(parents=True)
    assert _desktop_product_present(tmp_path) != 0
