#!/usr/bin/env python3
"""Build a self-contained hermes-slim bundle for one target.

    python slim/build_bundle.py --target darwin-x64 [--out dist] [--wheels DIR]

The bundle is a relocatable CPython (python-build-standalone, pinned with
sha256 in pm/lock.json) with every runtime dependency from uv.lock already
installed, the Hermes source tree, and launchers. The client machine only
unpacks it: no package resolution, no compilers, no downloads at install time.

A Linux host also builds every other target (a cross build): it stages its own
bundle first (WORK/host, or --host-work) and uses that interpreter wherever a
native build would run the target's, with the target facts from slim/cross.py.

Stdlib only, so it runs on any Python 3.11+.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PureWindowsPath

REPO = Path(__file__).resolve().parent.parent
SLIM_DIR = Path(__file__).resolve().parent
if str(SLIM_DIR) not in sys.path:
    sys.path.insert(0, str(SLIM_DIR))

try:
    from slim import _env, cross, macos_floor, win7_candidate
    from slim._env import EnvKey
except ImportError:
    import _env
    import cross
    import macos_floor
    import win7_candidate
    from _env import EnvKey


class BundleTarget(Enum):
    DARWIN_X64 = "darwin-x64"
    DARWIN_ARM64 = "darwin-arm64"
    WIN32_X64 = "win32-x64"
    WIN32_ARM64 = "win32-arm64"
    LINUX_X64_MUSL = "linux-x64-musl"
    LINUX_X64 = "linux-x64"
    LINUX_ARM64 = "linux-arm64"

    @classmethod
    def parse(cls, raw: str) -> BundleTarget:
        for member in cls:
            if member.value == raw:
                return member
        raise ValueError(f"unsupported bundle target: {raw!r}")

    @property
    def is_windows(self) -> bool:
        return self in (BundleTarget.WIN32_X64, BundleTarget.WIN32_ARM64)

    @property
    def is_darwin(self) -> bool:
        return self in (BundleTarget.DARWIN_X64, BundleTarget.DARWIN_ARM64)

    @property
    def is_glibc(self) -> bool:
        return self in (BundleTarget.LINUX_X64, BundleTarget.LINUX_ARM64)


@dataclass(frozen=True)
class ArtifactPin:
    url: str
    sha256: str

    @classmethod
    def from_lock_entry(cls, raw: Mapping[str, object]) -> ArtifactPin:
        return cls(url=str(raw["url"]), sha256=str(raw["sha256"]))


@dataclass(frozen=True)
class BundleMetadata:
    target: str
    commit: str
    version: str
    extras: tuple[str, ...]

    def to_json_dict(self) -> dict[str, object]:
        return {
            "target": self.target,
            "commit": self.commit,
            "version": self.version,
            "extras": list(self.extras),
        }


TARGETS: tuple[str, ...] = tuple(t.value for t in BundleTarget)
# Oldest glibc a glibc bundle runs on: 2.28 is Debian 10, Ubuntu 20.04, RHEL 8 (the
# manylinux_2_28 platforms in cross.UV_PLATFORM). python-build-standalone itself needs only
# 2.17. install.sh checks the same floor.
GLIBC_TARGETS: tuple[str, ...] = (BundleTarget.LINUX_X64.value, BundleTarget.LINUX_ARM64.value)
# Extras the slim bundle ships. Gateway + Telegram + MCP + free web search.
# `sms` is just aiohttp, which the gateway API server (/health) needs.
EXTRAS = ("telegram", "mcp", "ddgs", "sms")
# Source paths excluded from app/. Desktop (apps/), dashboard (web/), TUI (ui-tui/),
# and icons (assets/) stay in so `hermes desktop`, `hermes webapp`, `hermes dashboard`,
# and `hermes --tui` work out of the box with the bundled Node/npm runtime.
APP_EXCLUDE = {
    ".git", ".github", "website", "tests", "tests-js", "evals",
    "node_modules", "dist", "build", ".venv", "docker", "nix", "contributors", ".clud",
    "wheels",
}
# npm ci validates every locked workspace manifest in package-lock.json; keep the
# manifest for tests-js even though its test sources stay excluded.
APP_INCLUDE_FILES = {"tests-js/package.json"}
# Stdlib parts Hermes never imports: its own test suite, IDLE, Tk and the pip bootstrapper.
STDLIB_PRUNE = ("test", "idlelib", "tkinter", "turtledemo", "turtle.py", "ensurepip", "__phello__")
# Tcl/Tk payload that only _tkinter loads (lib/ on Unix, the interpreter root on Windows).
# Versioned names only: on Windows python/lib *is* the stdlib (case-insensitive), where a bare
# "thread*" took threading.py with it.
TK_GLOBS = ("tcl[0-9]*", "tk[0-9]*", "libtcl*", "libtk*", "itcl[0-9]*", "thread[0-9]*", "_tkinter*")

_SYS_PREFIX = {"darwin": "darwin", "win32": "win32"}
_ARCH_NAME = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def host_target() -> str:
    sysname = _SYS_PREFIX.get(sys.platform, "linux")
    arch = _ARCH_NAME[platform.machine().lower()]
    t = f"{sysname}-{arch}"
    if sysname == "linux" and Path("/etc/alpine-release").exists():
        t += "-musl"
    return t


def _lock_artifacts(package: str) -> dict[str, ArtifactPin]:
    lock = json.loads((REPO / "pm" / "lock.json").read_text(encoding="utf-8"))
    raw_artifacts = lock["packages"][package]["artifacts"]
    return {
        target: ArtifactPin.from_lock_entry(entry)
        for target, entry in raw_artifacts.items()
        if isinstance(entry, Mapping)
    }


def pin(package: str, target: str) -> ArtifactPin:
    return _lock_artifacts(package)[target]


# pm/lock.json pins python-build-standalone's `install_only` builds, which carry full
# debug info (python3 and libpython are ~47 MiB each, mostly symbols). The bundle uses
# the same release's `install_only_stripped` build; stripping ourselves is not safe
# (Debian 12's binutils strip breaks the glibc interpreter). Hashes from the release's
# SHA256SUMS; update them with the python pin.
STRIPPED_PYTHON_SHA256: dict[str, str] = {
    "cpython-3.14.9+20261021-aarch64-apple-darwin-install_only_stripped.tar.gz":
        "9f8c3480b8f0db553c270db548e8a21ae8e39df412e5661d66e8050c5c6ed2a8",
    "cpython-3.14.9+20261021-x86_64-apple-darwin-install_only_stripped.tar.gz":
        "9957784870f6eb613ab82fa7ac3201627940f493e6643c749fb3f126930a4232",
    "cpython-3.14.9+20261021-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz":
        "6f77731d85a14ed848dd4041478cd3ed511523caa3d896b84b436a7edf13cf62",
    "cpython-3.14.9+20261021-x86_64-pc-windows-msvc-install_only_stripped.tar.gz":
        "57cc230da61d897e8e593511c9dac781491675a036cb727b7de5cb7a62ceebea",
    "cpython-3.14.9+20261021-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz":
        "561e91c1cadf30e84aec94d1917384ae3267e5f3e6e135e51fd1578bb19f4064",
    "cpython-3.14.9+20261021-x86_64-unknown-linux-musl-install_only_stripped.tar.gz":
        "eb38460d0184268070aef47fa6b0774be8455d09d00f606a51f80de1f1ec9fc7",
}


# Windows: python.org's own CPython (the NuGet `python` package, same 3.14.9), whose every
# binary is Authenticode-signed by the Python Software Foundation. python-build-standalone's
# Windows build is unsigned, and Smart App Control blocks unsigned interpreters outright.
NUGET_PYTHON: dict[BundleTarget, ArtifactPin] = {
    BundleTarget.WIN32_X64: ArtifactPin(
        url="https://api.nuget.org/v3-flatcontainer/python/3.14.9/python.3.14.9.nupkg",
        sha256="7cd9d07aec975212344dc6f7e45019378cf6775dd564181e269010a1eddaaec7",
    ),
    BundleTarget.WIN32_ARM64: ArtifactPin(
        url="https://api.nuget.org/v3-flatcontainer/pythonarm64/3.14.9/pythonarm64.3.14.9.nupkg",
        sha256="979ba7a2f09d18e7bc17e47b15264e49189fe73227cd772b3f856c29663f019a",
    ),
}


def python_pin(target: BundleTarget | str) -> ArtifactPin:
    parsed = target if isinstance(target, BundleTarget) else BundleTarget.parse(target)
    if parsed in NUGET_PYTHON:
        return NUGET_PYTHON[parsed]
    url = pin("python", parsed.value).url.replace("-install_only.tar.gz", "-install_only_stripped.tar.gz")
    name = url.rsplit("/", 1)[-1]
    if name not in STRIPPED_PYTHON_SHA256:
        raise SystemExit(f"no sha256 for {name}: pm/lock.json moved the python pin; add it to STRIPPED_PYTHON_SHA256")
    return ArtifactPin(url=url, sha256=STRIPPED_PYTHON_SHA256[name])


def python_version(target: BundleTarget | str) -> str:
    """X.Y.Z of the CPython the target's bundle ships."""
    name = python_pin(target).url.rsplit("/", 1)[-1]
    return name.split("-")[1].split("+")[0] if name.startswith("cpython-") else name.split(".", 1)[1].rsplit(".", 1)[0]


DOWNLOAD_ATTEMPTS = 5


def _download(url: str, dest: Path) -> None:
    """Fetch *url*, riding out the DNS and connection drops hosted runners have now and then."""
    part = dest.with_name(f"{dest.name}.part")
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
                shutil.copyfileobj(r, f)
            part.replace(dest)
            return
        except OSError as exc:  # URLError and socket timeouts are OSErrors
            refused = isinstance(exc, urllib.error.HTTPError) and exc.code < 500
            if refused or attempt == DOWNLOAD_ATTEMPTS:
                raise
            print(f"  {exc}; retrying ({attempt}/{DOWNLOAD_ATTEMPTS})", flush=True)
            time.sleep(2**attempt)


def fetch(url: str, sha256: str, dest_dir: Path) -> Path:
    dest = dest_dir / url.rsplit("/", 1)[-1]
    if not dest.exists():
        print(f"fetch {url}", flush=True)
        _download(url, dest)
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    if digest != sha256:
        dest.unlink()
        raise SystemExit(f"sha256 mismatch for {url}: {digest} != {sha256}")
    return dest


def unpack(archive: Path, dest: Path) -> None:
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)  # noqa: S202 -- hash-verified release archive
    else:
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="tar")


def stage_cua_driver(bundle: Path, target: BundleTarget | str, downloads: Path) -> Path | None:
    """Bake the pm/lock.json cua-driver pin (sha256-verified) into tools/cua-driver/, where
    tools/computer_use/cua_backend_driver.py:bundled_cua_driver_cmd finds it, so computer use works
    with no first-use download (a bundle carries no PM runtime). Same staging as PM's CuaDriver
    package: unwrap the release directory when present. None for targets cua-driver
    publishes no build for (musl); there the agent's skill names the gap."""
    parsed = target if isinstance(target, BundleTarget) else BundleTarget.parse(target)
    artifact = _lock_artifacts("cua-driver").get(parsed.value)
    if artifact is None:
        print(f"cua-driver: no {parsed.value} build in pm/lock.json; computer use stays unavailable", flush=True)
        return None
    dest = bundle / "tools" / "cua-driver"
    scratch = downloads / f"cua-driver-{parsed.value}"
    shutil.rmtree(scratch, ignore_errors=True)
    unpack(fetch(artifact.url, artifact.sha256, downloads), scratch)
    entries = list(scratch.iterdir())
    root = entries[0] if len(entries) == 1 and entries[0].is_dir() and not entries[0].name.endswith(".app") else scratch
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(root), dest)
    shutil.rmtree(scratch, ignore_errors=True)
    binary = dest / (
        "ComputerUse.app/Contents/MacOS/cua-driver" if parsed.is_darwin
        else "cua-driver.exe" if parsed.is_windows else "cua-driver"
    )
    if not binary.is_file():
        raise SystemExit(f"cua-driver archive for {parsed.value} has no {binary.relative_to(dest)}")
    return binary


def find_exe(root: Path, names: tuple[str, ...]) -> Path:
    for name in names:
        for p in sorted(root.rglob(name)):
            if p.is_file():
                return p
    raise SystemExit(f"no {names} under {root}")


def run(cmd: Sequence[object], *, proc_env: _env.EnvMap | None = None, **kw) -> subprocess.CompletedProcess:
    argv = [str(c) for c in cmd]
    print("+", shlex.join(argv), flush=True)
    if proc_env is not None:
        return _env.run_with_env(argv, proc_env, check=True, **kw)
    return subprocess.run(argv, check=True, **kw)


def should_include_app_path(rel: str) -> bool:
    """Whether a tracked repo path belongs in bundle/app."""
    if not rel:
        return False
    if rel in APP_INCLUDE_FILES:
        return True
    return rel.split("/", 1)[0] not in APP_EXCLUDE


def stage_app_sources(repo: Path, app: Path) -> None:
    """Copy tracked source files (plus unignored new files, minus dev/site trees) into bundle/app."""
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo, capture_output=True, check=True, timeout=60,
    ).stdout
    for rel in tracked.decode().split("\0"):
        if not should_include_app_path(rel):
            continue
        src = repo / rel
        if src.is_file():
            (app / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, app / rel, follow_symlinks=False)


# The desktop build compiles these with Xcode's clang. A customer's Mac usually has none, and asking
# for it opens Apple's install dialog, so the bundle ships them compiled (macos-sysroot.mjs).
DESKTOP_HELPERS = ("command-screenshot-monitor", "hud-modifier-monitor")
_CLANG_ARCH = {BundleTarget.DARWIN_X64: "x86_64", BundleTarget.DARWIN_ARM64: "arm64"}


def stage_desktop_helpers(app: Path, target: BundleTarget) -> None:
    """Compile the macOS desktop helpers into app/, natively on a Mac or with soldr elsewhere."""
    arch = _CLANG_ARCH[target]
    if sys.platform == "darwin":
        compiler: list[object] = ["xcrun", "clang", "-arch", arch]
    else:
        compiler = ["soldr", "cc", "--target", f"{arch.replace('arm64', 'aarch64')}-apple-darwin"]
    native = app / "apps" / "desktop" / "electron" / "native"
    prebuilt = native / "prebuilt"
    prebuilt.mkdir()
    for name in DESKTOP_HELPERS:
        run([
            *compiler, "-mmacosx-version-min=11.0", "-fobjc-arc", "-fblocks", "-O2", "-Wall", "-Wextra",
            "-framework", "Cocoa", "-framework", "CoreGraphics", native / f"{name}.m", "-o", prebuilt / name,
        ])


def write_launchers(bundle: Path, windows: bool) -> None:
    bindir = bundle / "bin"
    bindir.mkdir(exist_ok=True)
    if windows:
        for name, script in (("hermes", "app\\hermes"), ("hermes-slim-setup", "app\\slim\\setup.py")):
            (bindir / f"{name}.cmd").write_text(
                "@echo off\r\n"
                "set \"HS_ROOT=%~dp0..\"\r\n"
                "set \"PYTHONPATH=%HS_ROOT%\\app\"\r\n"
                "set \"HERMES_SLIM=1\"\r\n"
                + (
                    "if not defined HERMES_DESKTOP_HERMES set \"HERMES_DESKTOP_HERMES=%HS_ROOT%\\bin\\hermes.cmd\"\r\n"
                    "if not defined HERMES_DESKTOP_PYTHON set \"HERMES_DESKTOP_PYTHON=%HS_ROOT%\\python\\python.exe\"\r\n"
                    if name == "hermes" else ""
                )
                # `hermes update` moves a bundle, not a git checkout: slim/update.py.
                + (
                    "if /i \"%~1\"==\"update\" (\"%HS_ROOT%\\python\\python.exe\" \"%HS_ROOT%\\app\\slim\\update.py\" %* & exit /b)\r\n"
                    if name == "hermes" else ""
                )
                + f"\"%HS_ROOT%\\python\\python.exe\" \"%HS_ROOT%\\{script}\" %*\r\n",
                encoding="utf-8",
                newline="",
            )
    else:
        for name, script in (("hermes", "app/hermes"), ("hermes-slim-setup", "app/slim/setup.py")):
            p = bindir / name
            p.write_text(
                "#!/bin/sh\n"
                # Resolve symlinks (install.sh links these into ~/.local/bin).
                'self="$0"\n'
                'while [ -L "$self" ]; do l="$(readlink "$self")"; case "$l" in /*) self="$l" ;; *) self="$(dirname "$self")/$l" ;; esac; done\n'
                'HS_ROOT="$(cd "$(dirname "$self")/.." && pwd)"\n'
                'export PYTHONPATH="$HS_ROOT/app"\n'
                "export HERMES_SLIM=1\n"
                + (
                    'export HERMES_DESKTOP_HERMES="${HERMES_DESKTOP_HERMES:-$HS_ROOT/bin/hermes}"\n'
                    'export HERMES_DESKTOP_PYTHON="${HERMES_DESKTOP_PYTHON:-$HS_ROOT/python/bin/python3}"\n'
                    if name == "hermes" else ""
                )
                # `hermes update` moves a bundle, not a git checkout: slim/update.py.
                + (
                    '[ "${1:-}" = update ] && exec "$HS_ROOT/python/bin/python3" "$HS_ROOT/app/slim/update.py" "$@"\n'
                    if name == "hermes" else ""
                )
                + f'exec "$HS_ROOT/python/bin/python3" "$HS_ROOT/{script}" "$@"\n',
                encoding="utf-8",
            )
            p.chmod(0o755)


def write_stamp(app: Path, python: Path) -> None:
    """Give the bundle Hermes' packaged-build identity (it has no .git to read).

    Without it `hermes --version` says "vunknown", and `hermes update` treats the tree
    as a git checkout it can move. `external`: a new bundle, not hermes update, replaces it.
    """
    described = subprocess.run(
        ["git", "describe", "--tags", "--match", "v*", "--long"],
        cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    ).stdout.strip()
    tag, distance, _ = described.rsplit("-", 2) if described else ("v0.0.0", "0", "")
    stamp = app / "install-stamp.json"
    run(
        [
            python, REPO / "scripts" / "write_install_stamp.py", "--output", stamp,
            "--base-version", tag.removeprefix("v"), "--distance", distance,
            "--source", "ci", "--update-mechanism", "external",
        ],
        cwd=REPO,
    )
    # pm.paths.bundled_store_root: PM reads the prebuilt tools from here (#142).
    data = json.loads(stamp.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data["bundledStore"] = "../pm-store"
        stamp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _pm_tools_env(bundle: Path, home: Path, base_env: Mapping[str, str] | None = None) -> _env.EnvMap:
    """Environment for staging PM tools. Self-hosted runners often inject an HTTP npm mirror
    (e.g. http://172.17.0.1:7879/npm/), which pm.downloader refuses as non-HTTPS; force the
    public HTTPS registry unless an explicit HTTPS mirror is configured."""
    source = _env.snapshot() if base_env is None else _env.EnvMap(base_env)
    https_registry = ""
    for candidate in source.get_case_insensitive(EnvKey.NPM_CONFIG_REGISTRY):
        stripped = candidate.strip()
        if stripped.startswith("https://"):
            https_registry = stripped
    return _env.child_env(
        source,
        remove_case_insensitive=(EnvKey.NPM_CONFIG_REGISTRY,),
        values={
            EnvKey.NPM_CONFIG_REGISTRY: https_registry or "https://registry.npmjs.org/",
            EnvKey.PYTHONPATH: str(bundle / "app"),
            EnvKey.HERMES_HOME: str(home),
        },
    )


def stage_pm_tools(bundle: Path, python: Path, target: str, work: Path) -> None:
    """Node, npm, ripgrep and py-spy (plus git on Windows) into bundle/pm-store, through PM itself
    (slim/pm_tools.py), so a client never downloads them (#142). Native builds only:
    npm's install step runs the target's node."""
    home = work / "pm-home"
    shutil.rmtree(home, ignore_errors=True)
    proc_env = _pm_tools_env(bundle, home)
    run([python, REPO / "slim" / "pm_tools.py", "stage", bundle, target], proc_env=proc_env)


def slim_python(python_root: Path, stdlib: Path) -> None:
    """Drop the stdlib parts a bundle never runs."""
    if not (stdlib / "os.py").is_file():
        raise SystemExit(f"no stdlib at {stdlib}")
    for name in STDLIB_PRUNE:
        p = stdlib / name
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    for d in (stdlib / "lib-dynload", python_root / "DLLs", python_root / "lib", python_root):
        if d.is_dir():
            for pattern in TK_GLOBS:
                for p in d.glob(pattern):
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
    shutil.rmtree(python_root / "include", ignore_errors=True)
    shutil.rmtree(python_root / "tcl", ignore_errors=True)


def precompile(bundle: Path, python: Path, windows: bool, work: Path) -> None:
    """Ship bytecode for the modules a first launch imports, and only those.

    Compiling the whole tree adds ~20 MiB to the download for modules most
    installs never load. Instead run the client's own first steps (`hermes
    --version`, setup bringing the gateway to /health, loading the chat agent)
    so Python writes .pycs for exactly what they import, then rewrite those as
    unchecked-hash: valid whatever mtimes unpacking gives the sources (zip keeps
    only 2-second ones), and never re-checked against the source.
    """
    home = work / "warm-home"
    shutil.rmtree(home, ignore_errors=True)
    proc_env = _env.child_env(
        remove=(EnvKey.PYTHONPATH, EnvKey.PYTHONHOME, EnvKey.PYTHONDONTWRITEBYTECODE),
        values={
            EnvKey.HERMES_HOME: str(home),
            EnvKey.HERMES_NONINTERACTIVE: "1",
            EnvKey.PYTHONPATH: str(bundle / "app"),
            EnvKey.HERMES_SLIM: "1",
        },
    )
    bindir = bundle / "bin"
    hermes = bindir / ("hermes.cmd" if windows else "hermes")
    setup = bindir / ("hermes-slim-setup.cmd" if windows else "hermes-slim-setup")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    run([hermes, "--version"], proc_env=proc_env, stdout=subprocess.DEVNULL)
    try:
        run(
            [
                setup, "--non-interactive", "--first-name", "Warm", "--last-name", "Up", "--openrouter-key",
                "sk-or-v1-" + "0" * 64, "--skip-online-checks", "--api-port", port, "--json",
            ],
            proc_env=proc_env,
            stdout=subprocess.DEVNULL,
            timeout=600,
        )
    finally:
        _env.run_with_env([str(hermes), "gateway", "stop"], proc_env, capture_output=True, timeout=120, check=False)
    run([python, "-c", "import cli, run_agent"], proc_env=proc_env, cwd=bundle / "app", stdout=subprocess.DEVNULL)
    shutil.rmtree(home, ignore_errors=True)

    sources = []
    for pyc in bundle.rglob("*.pyc"):
        src = pyc.parent.parent / (pyc.name.split(".", 1)[0] + ".py")
        pyc.unlink()
        if src.is_file():
            sources.append(str(src))
    listing = work / "warm-modules.txt"
    listing.write_text("\n".join(sources) + "\n", encoding="utf-8")
    print(f"precompiling {len(sources)} modules the first launch imports", flush=True)
    run(
        [python, "-m", "compileall", "-q", "-i", listing, "--invalidation-mode", "unchecked-hash"],
        stdout=subprocess.DEVNULL,
    )


def precompile_cross(bundle: Path, target: str, runner: Path, host_work: Path, work: Path) -> None:
    """precompile() for a target this host cannot run: the host bundle's warm-up list plus
    slim/warm/<target>.txt, compiled by the host's CPython of the same version (bytecode
    does not depend on the platform)."""
    version, host_version = python_version(target), python_version(host_target())
    if version.split(".")[:2] != host_version.split(".")[:2]:
        raise SystemExit(f"cross build needs the same CPython minor: host {host_version}, {target} {version}")
    host_bundle = host_work / "hermes-slim"
    keys = {
        cross.neutral(Path(line).relative_to(host_bundle).as_posix(), host_target(), host_version)
        for line in (host_work / "warm-modules.txt").read_text(encoding="utf-8").splitlines()
        if line
    }
    keys.update(cross.warm_extras(target))
    # The interpreter archive ships a few timestamp-based .pycs; a native build replaces them too.
    for pyc in bundle.rglob("*.pyc"):
        pyc.unlink()
    sources = sorted(str(p) for p in (bundle / cross.localize(k, target, version) for k in keys) if p.is_file())
    listing = work / "warm-modules.txt"
    listing.write_text("\n".join(sources) + "\n", encoding="utf-8")
    print(f"precompiling {len(sources)} modules a {target} first launch imports", flush=True)
    run(
        [runner, "-m", "compileall", "-q", "-i", listing, "--invalidation-mode", "unchecked-hash"],
        stdout=subprocess.DEVNULL,
    )


def host_runner(wheels: Path | None, host_work: Path) -> Path:
    """The interpreter of this host's own bundle, staged (with its warm-up) when missing."""
    python = host_work / "hermes-slim" / "python" / "bin" / "python3"
    if not (python.is_file() and (host_work / "warm-modules.txt").is_file()):
        print(f"staging the {host_target()} bundle to run the cross build", flush=True)
        stage(host_target(), wheels, host_work, host_work)
    return python


def stage(target: str, wheels: Path | None, work: Path, host_work: Path, win7_inputs: Path | None = None) -> Path:
    """Assemble work/hermes-slim; package() turns it into the archive."""
    parsed = BundleTarget.parse(target)
    windows = parsed.is_windows
    cross_build = parsed.value != host_target()
    version = python_version(parsed)
    candidate, digests = win7_candidate.load_inputs(win7_inputs, version, REPO / "uv.lock") if win7_inputs else ({}, {})
    runner = host_runner(wheels, host_work) if cross_build else None
    bundle = work / "hermes-slim"
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir(parents=True)

    downloads = work / "downloads"
    downloads.mkdir(exist_ok=True)

    py_pin = python_pin(parsed)
    if parsed in NUGET_PYTHON:
        # The interpreter lives under tools/; its bundled pip (with unsigned launcher stubs) is not needed.
        nuget = work / "nuget"
        shutil.rmtree(nuget, ignore_errors=True)
        runtime_archive = candidate.get("runtime") or fetch(py_pin.url, py_pin.sha256, downloads)
        with zipfile.ZipFile(runtime_archive) as z:
            z.extractall(nuget)  # noqa: S202 -- hash-verified NuGet package
        shutil.move(nuget / "tools", bundle / "python")
        for p in (bundle / "python" / "Lib" / "site-packages").glob("pip*"):
            shutil.rmtree(p)
    else:
        unpack(fetch(py_pin.url, py_pin.sha256, downloads), bundle)  # -> bundle/python/
    python = bundle / "python" / ("python.exe" if windows else "bin/python3")
    # The interpreter that runs build steps: the target's own, or the host bundle's.
    runner = runner or python

    uv_dir = work / "uv"
    if not uv_dir.exists():
        uv_pin = pin("uv", host_target())
        unpack(fetch(uv_pin.url, uv_pin.sha256, downloads), uv_dir)
    uv = find_exe(uv_dir, ("uv.exe", "uv"))
    if sys.platform != "win32":
        uv.chmod(0o755)

    uv_env = _env.child_env(values={EnvKey.UV_NO_CONFIG: "1", EnvKey.UV_PYTHON_DOWNLOADS: "never"})
    reqs = work / "requirements.txt"
    export: list[object] = [
        uv, "export", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes",
        "--format", "requirements.txt", "-o", reqs,
    ]
    for extra in EXTRAS:
        export += ["--extra", extra]
    run(export, cwd=REPO, proc_env=uv_env)
    if candidate:
        win7_candidate.select_wheels(
            reqs, {key: path for key, path in candidate.items() if key != "runtime"}
        )

    if cross_build:
        # Resolve the markers here: uv's Windows platform calls the machine x86_64, not AMD64.
        pins = cross.select_requirements(reqs.read_text(encoding="utf-8"), cross.marker_env(parsed.value, version))
        reqs.write_text("\n".join(pins) + "\n", encoding="utf-8")
        install: list[object] = [
            uv, "pip", "install", "--python", runner, "--target", bundle / cross.site_packages(parsed.value, version),
            "--python-platform", cross.UV_PLATFORM[parsed.value], "--python-version", version,
            "--no-deps", "--no-build", "-r", reqs,
        ]
    else:
        install = [uv, "pip", "install", "--python", python, "--break-system-packages", "--no-deps", "--no-build", "-r", reqs]
        if parsed.is_glibc:
            # Otherwise uv picks wheels for the build host's glibc, and a bundle built on a new
            # distro refuses to load on an older one.
            install += ["--python-platform", cross.UV_PLATFORM[parsed.value]]
    if wheels and wheels.is_dir():
        install += ["--find-links", wheels]
    log = work / "install.log"
    with open(log, "w", encoding="utf-8") as f:
        proc = _env.run_with_env(
            [str(c) for c in install],
            uv_env,
            cwd=REPO, stdout=f, stderr=subprocess.STDOUT, timeout=3600, check=False,
        )
    text = log.read_text(encoding="utf-8")
    print(text[-20000:])
    if proc.returncode:
        # --no-build: a package with no wheel for this target fails here instead of compiling.
        # Fix it by publishing a wheel to hermes-slim/wheels, not by compiling in the bundle.
        raise SystemExit(f"dependency install failed on {parsed.value} (see log above)")
    if cross_build:
        # --target leaves uv's lock and console scripts for the build host (the launchers
        # never use them; a native install puts its own in python/bin).
        sp = bundle / cross.site_packages(parsed.value, version)
        shutil.rmtree(sp / "bin", ignore_errors=True)
        (sp / ".lock").unlink(missing_ok=True)

    stage_cua_driver(bundle, parsed, downloads)

    app = bundle / "app"
    stage_app_sources(REPO, app)
    if parsed.is_darwin:
        stage_desktop_helpers(app, parsed)
    write_stamp(app, runner)
    if cross_build:
        print(
            f"pm-store: skipped in a cross build (npm's install runs {parsed.value}'s node); "
            "the client's PM downloads managed tools on demand",
            flush=True,
        )
    else:
        stage_pm_tools(bundle, python, parsed.value, work)
    write_launchers(bundle, windows)
    slim_python(bundle / "python", bundle / cross.stdlib_dir(parsed.value, version))
    if cross_build:
        precompile_cross(bundle, parsed.value, runner, host_work, work)
    else:
        precompile(bundle, python, windows, work)
    if candidate:
        (bundle / win7_candidate.RECEIPT).write_text(json.dumps(digests, indent=2), encoding="utf-8")
    if windows:
        write_unsigned_list(bundle, work)
    if parsed.is_darwin:
        macos_floor.check(bundle)
    return bundle


def catalog_entry(rel: Path) -> str:
    """One line of the signing catalog. azure/artifact-signing-action's ArtifactSigning
    module (Get-CatalogFileList) resolves each line with Resolve-Path, which reads
    PowerShell wildcards: PortableGit's usr\\bin\\[.exe failed the whole signing step with
    "The specified wildcard character pattern is not valid". A backtick escapes them,
    as [WildcardPattern]::Escape does, and the module then holds the literal path."""
    return "".join(f"`{c}" if c in "`[]*?" else c for c in str(rel))


def write_unsigned_list(bundle: Path, work: Path) -> None:
    """Smart App Control runs only signed binaries, wheels' .pyd/.dll included. List what
    the bundle ships unsigned; CI signs exactly these (Authenticode) before package()."""
    from pe_signatures import scan

    signed, unsigned = scan(bundle)
    # The signing action resolves each catalog line against the catalog's own folder.
    (work / "unsigned.txt").write_text(
        "".join(f"{catalog_entry(p.relative_to(work))}\n" for p in unsigned),
        encoding="utf-8",
    )
    print(f"{len(signed)} binaries signed upstream, {len(unsigned)} to sign: {work / 'unsigned.txt'}", flush=True)


def write_remaining_unsigned_list(
    roots: list[Path], work: Path, output_name: str = "unsigned-retry.txt"
) -> int:
    """Scan *roots* for still-unsigned PE files and write a Windows retry signing catalog (#236)."""
    from pe_signatures import scan

    remaining: list[Path] = []
    for root in roots:
        if root.is_dir():
            _signed, unsigned = scan(root)
            remaining.extend(unsigned)
    lines = [
        f"{catalog_entry(PureWindowsPath(*path.relative_to(work).parts))}\n"
        for path in remaining
    ]
    out = work / output_name
    out.write_text("".join(lines), encoding="utf-8")
    print(f"{len(remaining)} unsigned binaries remaining: {out}", flush=True)
    return len(remaining)


def package(target: str, out: Path, work: Path, host_work: Path) -> Path:
    parsed = BundleTarget.parse(target)
    windows = parsed.is_windows
    bundle = work / "hermes-slim"
    candidate = (bundle / win7_candidate.RECEIPT).is_file()
    if candidate and parsed is not BundleTarget.WIN32_X64:
        raise ValueError("Windows 7 candidates can only be packaged for win32-x64")
    python = bundle / "python" / ("python.exe" if windows else "bin/python3")
    if parsed.value != host_target():
        python = host_work / "hermes-slim" / "python" / "bin" / "python3"
    out.mkdir(parents=True, exist_ok=True)
    rev = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
    ).stdout.strip() or "dev"
    version = subprocess.run(
        ["git", "describe", "--tags", "--match", "v*"],
        cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
    ).stdout.strip() or rev
    meta = BundleMetadata(target=parsed.value, commit=rev, version=version, extras=EXTRAS)
    (bundle / "BUNDLE.json").write_text(json.dumps(meta.to_json_dict(), indent=2), encoding="utf-8")
    name = f"hermes-slim-{rev}-{parsed.value}"
    if candidate:
        name += "-win7-candidate"
    if parsed is BundleTarget.WIN32_X64:
        # Transition (#141): installers older than the .tar.zst switch look only for an x64
        # zip. Drop this once a release has shipped both.
        legacy = out / f"{name}.zip"
        with zipfile.ZipFile(legacy, "w", zipfile.ZIP_DEFLATED) as z:
            for p in bundle.rglob("*"):
                z.write(p, p.relative_to(work))
        write_sha256(legacy)
        if candidate:
            return legacy
    # zstd -9: about as small as xz for this tree and several times faster to unpack. Written
    # as independent 8 MiB frames plus a seek table (slim/zstd_frames.py), so the release's
    # hermes-slim-unpack decodes it on every core; any other zstd still reads it as one
    # stream. The host Python may predate compression.zstd (3.14); the bundled one never does.
    archive = out / f"{name}.tar.zst"
    plain = work / f"{name}.tar"
    run(
        [
            python, "-c",
            "import sys, tarfile; t = tarfile.open(sys.argv[1], 'w'); "
            "t.add(sys.argv[2], arcname='hermes-slim'); t.close()",
            plain, bundle,
        ]
    )
    run([python, "-I", SLIM_DIR / "zstd_frames.py", plain, archive])
    plain.unlink()
    digest = write_sha256(archive)
    print(f"bundle: {archive} ({archive.stat().st_size // (1 << 20)} MiB) sha256={digest}")
    return archive


def write_sha256(archive: Path) -> str:
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_name(f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return digest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", default=host_target(), choices=TARGETS)
    ap.add_argument("--out", type=Path, default=REPO / "dist")
    ap.add_argument("--wheels", type=Path, help="directory of extra wheels (hermes-slim/wheels release assets)")
    ap.add_argument("--win7-inputs", type=Path, help="verified runtime and wheel manifest for native x64 Windows candidate")
    ap.add_argument("--work", type=Path, help="scratch directory (default: a temp dir)")
    ap.add_argument(
        "--host-work",
        type=Path,
        help="cross builds: where this host's own bundle is staged and reused (default: WORK/host)",
    )
    step = ap.add_mutually_exclusive_group()
    step.add_argument(
        "--stage-only",
        action="store_true",
        help="assemble WORK/hermes-slim and stop (Windows CI signs it next)",
    )
    step.add_argument("--package-only", action="store_true", help="archive an already staged WORK/hermes-slim")
    args = ap.parse_args()
    parsed_target = BundleTarget.parse(args.target)
    if args.win7_inputs and (
        parsed_target is not BundleTarget.WIN32_X64
        or host_target() != BundleTarget.WIN32_X64.value
        or args.package_only
    ):
        ap.error("--win7-inputs requires staging on a native x64 Windows host")
    # slim/warm/<target>.txt lists what a target imports beyond a linux-x64 first launch.
    if parsed_target.value != host_target() and host_target() != BundleTarget.LINUX_X64.value:
        raise SystemExit(f"cross builds run on linux-x64: host is {host_target()}, asked for {parsed_target.value}")
    work = (args.work or Path(tempfile.mkdtemp(prefix="hermes-slim-build-"))).resolve()
    work.mkdir(parents=True, exist_ok=True)
    host_work = (args.host_work or work / "host").resolve()
    if not args.package_only:
        stage(parsed_target.value, args.wheels, work, host_work, args.win7_inputs)
    if not args.stage_only:
        package(parsed_target.value, args.out.resolve(), work, host_work)


if __name__ == "__main__":
    main()
