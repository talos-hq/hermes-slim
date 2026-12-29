#!/usr/bin/env python3
"""Build hermes-slim-unpack (slim/unpack) for a bundle target, natively, with soldr.

    python slim/build_unpack.py TARGET OUT_DIR

Writes OUT_DIR/hermes-slim-unpack-TARGET (.exe on Windows) and its .sha256. CI signs it
with the bundle (Developer ID + notarization on macOS, Authenticode on Windows) and records
the .sha256 again, so the checksum the installers check describes the signed bytes. macOS builds
target macOS 11 like slim/build_zstd.sh, so the helper runs on every Mac the bundle does.
Linux builds are static musl binaries (linux-x64 serves the glibc and musl bundles alike),
both built on an x86_64 host: soldr's musl toolchain runs only there. The arm64 one is
checked under qemu-user (qemu-aarch64).
"""

from __future__ import annotations

import hashlib
import platform
import re
import shutil
import subprocess
import sys
from enum import Enum
from pathlib import Path

try:
    from slim import _env
    from slim._env import EnvKey
except ImportError:
    import _env
    from _env import EnvKey

CRATE = Path(__file__).resolve().parent / "unpack"
MACOS_MIN = "11.0"


class UnpackTarget(Enum):
    DARWIN_ARM64 = "darwin-arm64"
    DARWIN_X64 = "darwin-x64"
    WIN32_X64 = "win32-x64"
    WIN32_ARM64 = "win32-arm64"
    LINUX_X64 = "linux-x64"
    LINUX_ARM64 = "linux-arm64"

    @classmethod
    def parse(cls, raw: str) -> UnpackTarget | None:
        for member in cls:
            if member.value == raw:
                return member
        return None

    @property
    def triple(self) -> str:
        return _TARGET_TRIPLES[self]

    @property
    def is_windows(self) -> bool:
        return self in (UnpackTarget.WIN32_X64, UnpackTarget.WIN32_ARM64)

    @property
    def is_linux(self) -> bool:
        return self in (UnpackTarget.LINUX_X64, UnpackTarget.LINUX_ARM64)

    @property
    def is_darwin(self) -> bool:
        return self in (UnpackTarget.DARWIN_ARM64, UnpackTarget.DARWIN_X64)


_TARGET_TRIPLES: dict[UnpackTarget, str] = {
    UnpackTarget.DARWIN_ARM64: "aarch64-apple-darwin",
    UnpackTarget.DARWIN_X64: "x86_64-apple-darwin",
    UnpackTarget.WIN32_X64: "x86_64-pc-windows-msvc",
    UnpackTarget.WIN32_ARM64: "aarch64-pc-windows-msvc",
    # Static musl: one binary per arch runs on glibc and musl (Alpine) distributions alike.
    UnpackTarget.LINUX_X64: "x86_64-unknown-linux-musl",
    UnpackTarget.LINUX_ARM64: "aarch64-unknown-linux-musl",
}
TRIPLES: dict[str, str] = {target.value: triple for target, triple in _TARGET_TRIPLES.items()}


def asset_name(target: UnpackTarget | str) -> str:
    parsed = target if isinstance(target, UnpackTarget) else UnpackTarget.parse(target)
    suffix = ".exe" if (parsed.is_windows if parsed is not None else target.startswith("win32-")) else ""
    label = parsed.value if parsed is not None else target
    return f"hermes-slim-unpack-{label}{suffix}"


def macos_minimum(binary: Path) -> str:
    out = subprocess.run(
        ["otool", "-l", str(binary)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=60,
    ).stdout
    m = re.search(r"LC_BUILD_VERSION.*?\n\s*minos (\S+)", out, re.DOTALL)
    return m.group(1) if m else ""


def main() -> int:
    parsed = UnpackTarget.parse(sys.argv[1]) if len(sys.argv) == 3 else None
    if parsed is None:
        raise SystemExit(f"usage: build_unpack.py {{{','.join(TRIPLES)}}} OUT_DIR")
    out = Path(sys.argv[2])
    triple = parsed.triple
    proc_env = _env.child_env(values={EnvKey.MACOSX_DEPLOYMENT_TARGET: MACOS_MIN})
    # From the crate directory, so soldr picks up its rust-toolchain.toml. The musl targets
    # are not the runner's host: their standard library has to be added to the toolchain.
    _env.run_with_env(["soldr", "rustup", "target", "add", triple], proc_env, cwd=CRATE, check=True, timeout=600)
    _env.run_with_env(
        ["soldr", "cargo", "build", "--release", "--locked", "--target", triple],
        proc_env,
        cwd=CRATE,
        check=True,
        timeout=3600,
    )
    built = CRATE / "target" / triple / "release" / ("hermes-slim-unpack" + (".exe" if parsed.is_windows else ""))
    out.mkdir(parents=True, exist_ok=True)
    dest = out / asset_name(parsed)
    shutil.copyfile(built, dest)
    dest.chmod(0o755)
    # A cross-built Linux arm64 binary runs under qemu-user on an x86_64 host.
    runner = (
        ["qemu-aarch64"]
        if parsed is UnpackTarget.LINUX_ARM64 and platform.machine() not in ("aarch64", "arm64")
        else []
    )
    print(
        subprocess.run(
            [*runner, str(dest), "--version"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=60,
        ).stdout.strip()
    )
    if parsed.is_linux:
        linked = subprocess.run(
            ["file", "-L", str(dest)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=60,
        ).stdout
        if "statically linked" not in linked and "static-pie linked" not in linked:
            raise SystemExit(f"{dest.name} is not static: {linked.strip()}")
    if parsed.is_darwin:
        minos = macos_minimum(dest)
        if minos != MACOS_MIN:
            raise SystemExit(f"{dest.name} needs macOS {minos}, not {MACOS_MIN}")
    # Signing rewrites the binary, so CI records this again over the signed bytes.
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    dest.with_name(f"{dest.name}.sha256").write_text(f"{digest}  {dest.name}\n", encoding="utf-8")
    print(f"{dest} ({dest.stat().st_size // 1024} KiB) for {parsed.value} on {platform.machine()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
