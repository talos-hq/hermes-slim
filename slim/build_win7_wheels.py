#!/usr/bin/env python3
"""Build locked Rust PyO3 wheels for Windows 7 SP1 x64 (`x86_64-win7-windows-msvc`).

Each target wheel is built from its hash-verified sdist in ``uv.lock`` using the
pinned nightly toolchain with ``-Z build-std=std,panic_abort``, audited with
``win7_import_audit`` to guarantee zero Windows 8+/10+ hard imports, and repacked
into the locked upstream wheel metadata with regenerated ``RECORD`` and ``.sha256``.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

from build_bundle import REPO, fetch, write_sha256
from win7_candidate import SPECS_BY_KEY, WHEEL_SPECS, WheelSpec, locked_wheel_filename
from win7_import_audit import WIN7_FORBIDDEN_IMPORTS, parse_pe_imports

TARGET = "x86_64-win7-windows-msvc"
TOOLCHAIN = "nightly-2026-08-15"

__all__ = [
    "SPECS_BY_KEY",
    "TARGET",
    "TOOLCHAIN",
    "WHEEL_SPECS",
    "WheelSpec",
    "assert_win7_clean_pe",
    "build_wheel",
    "locked_wheel_filename",
    "replace_extension",
]


def assert_win7_clean_pe(binary: Path) -> None:
    """Fail closed if a freshly compiled extension hard-imports any Win8+/10+ API."""
    forbidden = [
        (dll, sym)
        for dll, sym, delay_load in parse_pe_imports(binary)
        if not delay_load and sym in WIN7_FORBIDDEN_IMPORTS
    ]
    if forbidden:
        detail = ", ".join(f"{dll}!{sym}" for dll, sym in forbidden)
        raise RuntimeError(f"{binary.name} still hard-imports Windows 8+/10+ APIs: {detail}")


def replace_extension(
    original: Path,
    extension: Path,
    output: Path,
    *,
    pyd_prefix: str = "pydantic_core/_pydantic_core.",
) -> None:
    """Keep upstream wheel metadata and regenerate RECORD for the replacement DLL."""
    payload = extension.read_bytes()
    digest = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).decode().rstrip("=")
    with zipfile.ZipFile(original) as wheel:
        (native,) = (
            name
            for name in wheel.namelist()
            if name.startswith(pyd_prefix) and name.endswith(".pyd")
        )
        (record,) = (name for name in wheel.namelist() if name.endswith(".dist-info/RECORD"))
        rows = list(csv.reader(io.StringIO(wheel.read(record).decode("utf-8"))))
        (row,) = (row for row in rows if row[0] == native)
        row[1:] = [f"sha256={digest}", str(len(payload))]
        updated = io.StringIO(newline="")
        csv.writer(updated).writerows(rows)
        replacement = {native: payload, record: updated.getvalue().encode("utf-8")}
        with zipfile.ZipFile(output, "w") as archive:
            for member in wheel.infolist():
                archive.writestr(
                    member,
                    replacement[member.filename] if member.filename in replacement else wheel.read(member),
                )


def _extract_runtime_sdk(runtime: Path, py_root: Path) -> tuple[Path, Path]:
    """Extract Python 3.14 import libraries and headers into a cross-build layout."""
    lib_dir = py_root / "libs" / "python314"
    inc_dir = py_root / "include" / "python314"
    lib_dir.mkdir(parents=True, exist_ok=True)
    inc_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(runtime) as archive:
        for member in archive.namelist():
            if member.startswith("tools/libs/") and member.endswith(".lib"):
                target = lib_dir / Path(member).name
                target.write_bytes(archive.read(member))
            elif member.startswith("tools/include/") and not member.endswith("/"):
                rel = Path(member).relative_to("tools/include")
                target = inc_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(member))
    if not (lib_dir / "python314.lib").is_file():
        raise FileNotFoundError(f"tools/libs/python314.lib missing from {runtime}")
    return lib_dir, inc_dir


def _configure_openssl_env(env: dict[str, str]) -> None:
    """Configure static OpenSSL discovery on Windows build hosts for cryptography."""
    env.setdefault("OPENSSL_STATIC", "1")
    env.setdefault("PYO3_PYTHON", sys.executable)
    candidates: list[Path] = []
    if env.get("OPENSSL_DIR"):
        candidates.append(Path(env["OPENSSL_DIR"]))
    candidates.extend(
        (
            Path(r"C:\vcpkg\installed\x64-windows-static"),
            Path(r"C:\Program Files\OpenSSL-Win64"),
            Path(r"C:\Program Files\OpenSSL"),
        )
    )
    for candidate in candidates:
        if not (candidate / "include" / "openssl").is_dir():
            continue
        env["OPENSSL_DIR"] = str(candidate)
        env.setdefault("OPENSSL_INCLUDE_DIR", str(candidate / "include"))
        for subdir in (r"lib\VC\x64\MD", r"lib\VC\x64\MT", "lib"):
            lib_path = candidate / subdir
            if (lib_path / "libssl_static.lib").is_file() and (lib_path / "libcrypto_static.lib").is_file():
                env.setdefault("OPENSSL_LIB_DIR", str(lib_path))
                env.setdefault("OPENSSL_LIBS", "libssl_static:libcrypto_static")
                return
            if (lib_path / "libssl.lib").is_file() and (lib_path / "libcrypto.lib").is_file():
                env.setdefault("OPENSSL_LIB_DIR", str(lib_path))
                env.setdefault("OPENSSL_LIBS", "libssl:libcrypto")
                return
        return


def _extract_sdist_root(sdist_tarball: Path, extract_dir: Path) -> Path:
    extract_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(sdist_tarball) as archive:
        archive.extractall(extract_dir, filter="data")
    dirs = [entry for entry in extract_dir.iterdir() if entry.is_dir()]
    if len(dirs) != 1:
        raise RuntimeError(f"expected single sdist directory in {extract_dir}, found {dirs}")
    return dirs[0]


def build_wheel(
    package_name: str,
    work: Path,
    runtime: Path,
    output: Path,
    *,
    lock_path: Path | None = None,
) -> Path:
    """Compile and repack a single locked Rust PyO3 wheel for Windows 7 SP1 x64."""
    spec = WHEEL_SPECS[package_name]
    lock = tomllib.loads((lock_path or (REPO / "uv.lock")).read_text(encoding="utf-8"))
    (package,) = (entry for entry in lock["package"] if entry["name"] == spec.package)
    (windows_wheel,) = (entry for entry in package["wheels"] if entry["url"].endswith(spec.wheel_tag))

    pkg_work = work / spec.key
    if pkg_work.exists():
        shutil.rmtree(pkg_work)
    downloads = pkg_work / "downloads"
    downloads.mkdir(parents=True)

    sdist = package["sdist"]
    sdist_tar = fetch(sdist["url"], sdist["hash"].removeprefix("sha256:"), downloads)
    source = _extract_sdist_root(sdist_tar, pkg_work / "src")
    wheel = fetch(windows_wheel["url"], windows_wheel["hash"].removeprefix("sha256:"), downloads)

    (source / "rust-toolchain.toml").write_text(
        f'[toolchain]\nchannel = "{TOOLCHAIN}"\ncomponents = ["rust-src"]\n',
        encoding="utf-8",
    )

    lib_dir, _inc_dir = _extract_runtime_sdk(runtime, pkg_work / "pyroot")
    env = dict(
        os.environ,
        PYO3_CROSS="1",
        PYO3_CROSS_PYTHON_VERSION="3.14",
        PYO3_CROSS_LIB_DIR=str(lib_dir),
        PYO3_BUILD_EXTENSION_MODULE="1",
    )
    if spec.needs_openssl:
        _configure_openssl_env(env)

    cmd = [
        *(["soldr", "cargo"] if spec.use_soldr else ["cargo"]),
        "build",
        *(["--locked"] if spec.locked else []),
        "--release",
        "--target",
        TARGET,
        "-Z",
        "build-std=std,panic_abort",
    ]
    if not spec.use_soldr:
        env.pop("RUSTC_WRAPPER", None)
        env.pop("CARGO_BUILD_RUSTC_WRAPPER", None)
    if spec.manifest_rel != "Cargo.toml":
        cmd.extend(["--manifest-path", spec.manifest_rel])
    if spec.cargo_features:
        cmd.extend(["--features", ",".join(spec.cargo_features)])

    subprocess.run(cmd, cwd=source, env=env, check=True, timeout=1800)

    dll = source / "target" / TARGET / "release" / spec.dll_name
    if not dll.is_file():
        raise FileNotFoundError(f"expected compiled extension at {dll}")
    assert_win7_clean_pe(dll)

    output.mkdir(parents=True, exist_ok=True)
    candidate = output / wheel.name
    replace_extension(wheel, dll, candidate, pyd_prefix=spec.pyd_prefix)
    write_sha256(candidate)
    return candidate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", nargs="?", type=Path)
    parser.add_argument("runtime", nargs="?", type=Path, help="Built CPython 3.14 x64 NuGet package")
    parser.add_argument("output", nargs="?", type=Path)
    parser.add_argument(
        "--package",
        action="append",
        choices=sorted(WHEEL_SPECS),
        help="Package(s) to rebuild (default: all declared Win7 Rust wheels)",
    )
    parser.add_argument("--list", action="store_true", help="Print declared Win7 wheel package names as JSON")
    args = parser.parse_args(argv)
    if args.list:
        print(json.dumps(list(WHEEL_SPECS)))
        return 0
    if args.work is None or args.runtime is None or args.output is None:
        parser.error("work, runtime, and output are required unless --list is set")
    packages = args.package or list(WHEEL_SPECS)
    for name in packages:
        print(build_wheel(name, args.work.resolve(), args.runtime.resolve(), args.output.resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
