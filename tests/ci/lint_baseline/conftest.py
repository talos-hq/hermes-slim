"""Fixtures for the lint gate tests."""

from __future__ import annotations

import os
import shutil
import subprocess
import sysconfig

import pytest


@pytest.fixture
def real_pyrighter(tmp_path, monkeypatch):
    """Path of the installed pyrighter, with its cache and servers confined to this test."""
    path = os.pathsep.join([sysconfig.get_path("scripts"), os.environ.get("PATH", "")])
    binary = shutil.which("pyrighter", path=path)
    assert binary, "pyrighter is missing from the test environment (dev dependency group)"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    yield binary
    for git_dir in tmp_path.glob("**/.git"):  # one server per checked directory, alive for an hour
        subprocess.run([binary, "--daemon-stop"], cwd=git_dir.parent, capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=60, check=False)
