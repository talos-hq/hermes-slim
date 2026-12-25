"""Shared paths and the app binary for the native desktop E2E layers (stdlib only)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

E2E_DIR = Path(__file__).resolve().parent
CRATE_DIR = E2E_DIR.parent
FIXTURES_DIR = CRATE_DIR / "fixtures"
GOLDEN_DIR = E2E_DIR / "golden"
BINARY_NAME = "hermes-desktop"
SIZE = (1280, 800)
BUILD_TIMEOUT = 900


class E2EError(RuntimeError):
    pass


def artifacts_dir(layer: str) -> Path:
    """A scratch directory outside the repo for one layer's output (``NATIVE_E2E_ARTIFACTS`` overrides)."""
    root = Path(os.environ.get("NATIVE_E2E_ARTIFACTS") or Path(tempfile.gettempdir()) / "hermes-native-e2e-artifacts")
    path = root / layer
    path.mkdir(parents=True, exist_ok=True)
    return path


def target_dir() -> Path:
    return Path(os.environ.get("CARGO_TARGET_DIR") or CRATE_DIR / "target")


def app_binary(*, build: bool = True, profile: str = "debug") -> tuple:
    """``(path, build_seconds)`` of the app binary; built through ``soldr cargo`` unless told not to.

    ``NATIVE_E2E_BIN`` names a prebuilt binary and skips the build.
    """
    named = os.environ.get("NATIVE_E2E_BIN")
    if named:
        if not Path(named).is_file():
            raise E2EError(f"NATIVE_E2E_BIN={named} does not exist")
        return Path(named), 0.0
    binary = target_dir() / profile / BINARY_NAME
    started = time.monotonic()
    if build:
        if not shutil.which("soldr"):
            raise E2EError("soldr is not on PATH (Rust is always built through `soldr cargo`)")
        command = ["soldr", "cargo", "build", "--bin", BINARY_NAME]
        if profile == "release":
            command.append("--release")
        result = subprocess.run(command, cwd=CRATE_DIR, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=BUILD_TIMEOUT, check=False)
        if result.returncode != 0:
            raise E2EError(f"`{' '.join(command)}` failed:\n{result.stderr[-4000:]}")
    if not binary.is_file():
        raise E2EError(f"{binary} is missing; build it with `soldr cargo build --bin {BINARY_NAME}` in {CRATE_DIR}")
    return binary, round(time.monotonic() - started, 2)
