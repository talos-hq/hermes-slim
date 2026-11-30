#!/usr/bin/env python3
"""Build the locked Pydantic Core wheel's extension for Windows 7 x64."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import os
import subprocess
import tarfile
import tomllib
import zipfile
from pathlib import Path

from build_bundle import REPO, fetch, write_sha256

TARGET = "x86_64-win7-windows-msvc"
TOOLCHAIN = "nightly-2026-08-15"
WHEEL_TAG = "-cp314-cp314-win_amd64.whl"


def replace_extension(original: Path, extension: Path, output: Path) -> None:
    """Keep upstream wheel metadata and regenerate RECORD for the replacement DLL."""
    payload = extension.read_bytes()
    digest = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).decode().rstrip("=")
    with zipfile.ZipFile(original) as wheel:
        native, = (name for name in wheel.namelist() if name.startswith("pydantic_core/_pydantic_core.") and name.endswith(".pyd"))
        record, = (name for name in wheel.namelist() if name.endswith(".dist-info/RECORD"))
        rows = list(csv.reader(io.StringIO(wheel.read(record).decode("utf-8"))))
        row, = (row for row in rows if row[0] == native)
        row[1:] = [f"sha256={digest}", str(len(payload))]
        updated = io.StringIO(newline="")
        csv.writer(updated).writerows(rows)
        replacement = {native: payload, record: updated.getvalue().encode("utf-8")}
        with zipfile.ZipFile(output, "w") as archive:
            for member in wheel.infolist():
                archive.writestr(member, replacement[member.filename] if member.filename in replacement else wheel.read(member))


def build(work: Path, runtime: Path, output: Path) -> Path:
    lock = tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))
    package, = (entry for entry in lock["package"] if entry["name"] == "pydantic-core")
    windows_wheel, = (entry for entry in package["wheels"] if entry["url"].endswith(WHEEL_TAG))
    downloads = work / "downloads"
    downloads.mkdir(parents=True)
    sdist = package["sdist"]
    with tarfile.open(fetch(sdist["url"], sdist["hash"].removeprefix("sha256:"), downloads)) as archive:
        archive.extractall(work, filter="data")
    source = work / f'pydantic_core-{package["version"]}'
    wheel = fetch(windows_wheel["url"], windows_wheel["hash"].removeprefix("sha256:"), downloads)
    (source / "rust-toolchain.toml").write_text(
        f'[toolchain]\nchannel = "{TOOLCHAIN}"\ncomponents = ["rust-src"]\n', encoding="utf-8"
    )
    with zipfile.ZipFile(runtime) as archive:
        archive.extract("tools/libs/python314.lib", path=work)
    env = dict(os.environ, PYO3_CROSS="1", PYO3_CROSS_PYTHON_VERSION="3.14",
               PYO3_CROSS_LIB_DIR=str(work / "tools" / "libs"), PYO3_BUILD_EXTENSION_MODULE="1")
    subprocess.run(
        ["soldr", "cargo", "build", "--locked", "--release", "--target", TARGET, "-Z", "build-std=std,panic_abort"],
        cwd=source, env=env, check=True, timeout=1800,
    )
    output.mkdir(parents=True, exist_ok=True)
    candidate = output / wheel.name
    replace_extension(wheel, source / "target" / TARGET / "release" / "_pydantic_core.dll", candidate)
    write_sha256(candidate)
    return candidate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("runtime", type=Path, help="Built CPython 3.14 x64 NuGet package")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(build(args.work.resolve(), args.runtime.resolve(), args.output.resolve()))


if __name__ == "__main__":
    main()
