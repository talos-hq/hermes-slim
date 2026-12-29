#!/usr/bin/env python3
"""Install hermes-slim for real on this Windows or macOS machine and audit the result.

    python slim/audit_install.py [--version latest|vX.Y.Z] [--work DIR] [--report FILE]
                                 [--public-installer]

Three properties (meta issue #138):

1. signed    every Windows PE (.exe/.dll/.pyd) has a valid Authenticode signature;
             every Mach-O carries a Developer ID signature that `codesign` accepts.
2. bundled   the release ships one .tar.zst per target with Python, Node, npm and ripgrep
             (and git on Windows; POSIX uses the system git by PM's design) inside,
             Hermes' PM resolves each of them in the bundle, and installing (plus a
             first `hermes --version`) never runs a package manager.
3. parallel  the bundle arrives as concurrent HTTP range requests, and independent
             downloads overlap instead of queueing, and the mirror install streams
             through the unpacker when the release publishes a frame index.

Two installs run with the checkout's own installer: one from the GitHub release
(what users get) and one with --archive against slim/tests/range_server.py serving the
same files, whose timing log shows which requests overlapped. --public-installer adds a
third run through the https://hermes-slim.com one-liner.

Writes a Markdown report (the job summary in CI) and exits 1 when any check fails.
Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import NewType

SLIM = Path(__file__).resolve().parent
if str(SLIM) not in sys.path:
    sys.path.insert(0, str(SLIM))

try:
    from slim import _env, macho_signatures
    from slim._env import EnvKey
except ImportError:
    import _env
    import macho_signatures
    from _env import EnvKey

REPO = "talos-hq/hermes-slim"
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
# Package managers an install must never start. Each is shadowed by a shim that logs
# the call and fails, so a hidden dependency on one shows up instead of silently working.
PACKAGE_MANAGERS = (
    "pip", "pip3", "uv", "uvx", "npm", "npx", "pnpm", "yarn", "brew", "port",
    "winget", "choco", "scoop",
)


class AuditArea(Enum):
    SIGNED = "signed"
    BUNDLED = "bundled"
    PARALLEL = "parallel"
    INSTALL = "install"
    UNPACK = "unpack"


class CheckStatus(Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    INFO = "INFO"

    @property
    def icon(self) -> str:
        return _STATUS_ICONS[self]


_STATUS_ICONS: dict[CheckStatus, str] = {
    CheckStatus.PASS: "✅ PASS",
    CheckStatus.FAIL: "❌ FAIL",
    CheckStatus.INFO: "ℹ️ INFO",
}


class PlatformTarget(Enum):
    WIN32_X64 = "win32-x64"
    WIN32_ARM64 = "win32-arm64"
    DARWIN_X64 = "darwin-x64"
    DARWIN_ARM64 = "darwin-arm64"


@dataclass(frozen=True)
class RuntimeSpec:
    package: str
    label: str


@dataclass(frozen=True)
class ReportRow:
    area: AuditArea
    check: str
    status: CheckStatus
    detail: str


@dataclass(frozen=True)
class DownloadEvent:
    start: float
    end: float
    method: str
    path: str
    byte_range: str


RawStatusText = NewType("RawStatusText", str)


class PeSignatureStatus(Enum):
    VALID = "Valid"
    OTHER = "Other"

    @classmethod
    def parse(cls, raw: str) -> PeSignatureStatus:
        return cls.VALID if raw == cls.VALID.value else cls.OTHER


@dataclass(frozen=True)
class PeSignatureRecord:
    path: str
    status: PeSignatureStatus
    raw_status: RawStatusText
    signer: str

    @property
    def is_valid(self) -> bool:
        return self.status is PeSignatureStatus.VALID

    @classmethod
    def from_json(cls, raw: Mapping[str, object]) -> PeSignatureRecord:
        raw_status = str(raw.get("Status") or "")
        return cls(
            path=str(raw.get("Path") or ""),
            status=PeSignatureStatus.parse(raw_status),
            raw_status=RawStatusText(raw_status),
            signer=str(raw.get("Signer") or ""),
        )


@dataclass(frozen=True)
class ReleaseInfo:
    tag_name: str
    assets: dict[str, str]

    @classmethod
    def from_github_json(cls, raw: Mapping[str, object]) -> ReleaseInfo:
        assets: dict[str, str] = {}
        raw_assets = raw.get("assets")
        if isinstance(raw_assets, list):
            for entry in raw_assets:
                if isinstance(entry, Mapping):
                    name = entry.get("name")
                    url = entry.get("browser_download_url")
                    if isinstance(name, str) and isinstance(url, str):
                        assets[name] = url
        return cls(tag_name=str(raw.get("tag_name") or ""), assets=assets)


# Runtimes Hermes' pm would otherwise download on first use (pm/lock.json).
# Resolved through Hermes' own PM (pm.installed_package) with the bundle's interpreter:
# the file existing is not enough, PM must find it there.
REQUIRED_RUNTIMES: tuple[RuntimeSpec, ...] = (
    RuntimeSpec("node", "Node.js"),
    RuntimeSpec("npm", "npm"),
    RuntimeSpec("ripgrep", "ripgrep"),
)
WINDOWS_RUNTIMES: tuple[RuntimeSpec, ...] = (RuntimeSpec("git", "git"),)
OPTIONAL_RUNTIMES: tuple[RuntimeSpec, ...] = (
    RuntimeSpec("ffmpeg", "ffmpeg"),
    RuntimeSpec("chromium", "Chromium"),
)
RESOLVE = """
import json, sys, pm
out = {}
for name in sys.argv[1:]:
    found = pm.installed_package(name)
    out[name] = str(found.binary) if found and found.binary else None
print(json.dumps(out))
"""


@dataclass
class Report:
    rows: list[ReportRow] = field(default_factory=list)
    details: list[str] = field(default_factory=list)

    def add(self, area: AuditArea, check: str, ok: bool | None, detail: str) -> None:
        status = CheckStatus.PASS if ok else (CheckStatus.INFO if ok is None else CheckStatus.FAIL)
        self.rows.append(ReportRow(area=area, check=check, status=status, detail=detail))
        print(f"[{status.value}] {area.value}: {check} — {detail}", flush=True)

    @property
    def failed(self) -> bool:
        return any(row.status is CheckStatus.FAIL for row in self.rows)

    def markdown(self, title: str) -> str:
        out = [f"## {title}", "", "| Area | Check | Result | Detail |", "|---|---|---|---|"]
        for row in self.rows:
            out.append(
                f"| {row.area.value} | {row.check} | {row.status.icon} | {row.detail.replace('|', '/')} |"
            )
        for block in self.details:
            out += ["", block]
        return "\n".join(out) + "\n"


def machine_target() -> tuple[PlatformTarget, PlatformTarget]:
    """(the target this machine should run natively, the target the installer picks)."""
    arm = (
        platform.machine().lower() in ("arm64", "aarch64")
        or _env.get_str(EnvKey.PROCESSOR_ARCHITEW6432).upper() == "ARM64"
        or _env.get_str(EnvKey.PROCESSOR_ARCHITECTURE).upper() == "ARM64"
    )
    if WINDOWS:
        # The installer falls back to win32-x64 when a release has no native bundle; main()
        # switches to the native one when it is published.
        return (PlatformTarget.WIN32_ARM64 if arm else PlatformTarget.WIN32_X64), PlatformTarget.WIN32_X64
    if MACOS:
        # Under Rosetta platform.machine() says x86_64; sysctl tells the truth.
        native_arm = subprocess.run(
            ["sysctl", "-n", "hw.optional.arm64"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
        ).stdout.strip() == "1"
        target = PlatformTarget.DARWIN_ARM64 if native_arm else PlatformTarget.DARWIN_X64
        return target, target
    sys.exit("audit_install.py audits Windows and macOS installs")


def fetch_release(version: str) -> ReleaseInfo:
    path = f"repos/{REPO}/releases/latest" if version == "latest" else f"repos/{REPO}/releases/tags/{version}"
    req = urllib.request.Request(f"https://api.github.com/{path}", headers={"Accept": "application/vnd.github+json"})
    token = _env.get(EnvKey.GH_TOKEN) or _env.get(EnvKey.GITHUB_TOKEN)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.load(resp)
    return ReleaseInfo.from_github_json(data if isinstance(data, Mapping) else {})


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=600) as resp, dest.open("wb") as f:
        shutil.copyfileobj(resp, f, 1 << 20)


def make_shims(root: Path, log: Path) -> Path:
    shims = root / "shims"
    shims.mkdir(parents=True, exist_ok=True)
    for name in PACKAGE_MANAGERS:
        if WINDOWS:
            (shims / f"{name}.cmd").write_text(f'@echo {name} %*>>"{log}"\r\n@exit /b 127\r\n', encoding="utf-8")
        else:
            shim = shims / name
            shim.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 127\n', encoding="utf-8")
            shim.chmod(0o755)
    return shims


def run(cmd: list[str], proc_env: _env.EnvMap, log: Path, timeout: int = 1800) -> tuple[int, float]:
    started = time.monotonic()
    with log.open("w", encoding="utf-8") as out:
        proc = _env.run_with_env(cmd, proc_env, stdout=out, stderr=subprocess.STDOUT, timeout=timeout, check=False)
    return proc.returncode, time.monotonic() - started


def installer_cmd(target_dir: Path, *, version: str | None = None, archive: str | None = None) -> list[str]:
    if WINDOWS:
        cmd = [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SLIM / "install.ps1"),
            "-Dir", str(target_dir), "-NoSetup",
        ]
        if archive:
            cmd += ["-Archive", archive]
        elif version and version != "latest":
            cmd += ["-Version", version]
        return cmd
    cmd = ["sh", str(SLIM / "install.sh"), "--dir", str(target_dir), "--no-setup"]
    if archive:
        cmd += ["--archive", archive]
    elif version and version != "latest":
        cmd += ["--version", version]
    return cmd


def without_zstd(proc_env: _env.EnvMap) -> _env.EnvMap:
    """PATH minus directories holding a zstd (Homebrew's on CI Macs), so the installer
    fetches its standalone helper the way it must on a stock Mac."""
    if WINDOWS:
        return proc_env
    path_val = proc_env.get_key(EnvKey.PATH, "")
    keep = [d for d in path_val.split(os.pathsep) if not (Path(d) / "zstd").exists()]
    return _env.child_env(proc_env, values={EnvKey.PATH: os.pathsep.join(keep)})


def overlap(intervals: list[tuple[float, float]]) -> int:
    """Most intervals open at one instant."""
    events = sorted([(s, 1) for s, _ in intervals] + [(e, -1) for _, e in intervals], key=lambda x: (x[0], x[1]))
    best = cur = 0
    for _, step in events:
        cur += step
        best = max(best, cur)
    return best


def check_downloads(report: Report, timing: Path, asset: str) -> None:
    rows: list[DownloadEvent] = []
    for line in timing.read_text(encoding="utf-8").splitlines() if timing.exists() else []:
        start, end, method, path, *rng = line.split(" ", 4)
        rows.append(
            DownloadEvent(
                start=float(start),
                end=float(end),
                method=method,
                path=path.lstrip("/"),
                byte_range=rng[0] if rng else "",
            )
        )
    gets = [r for r in rows if r.method == "GET"]
    bundle = [r for r in gets if r.path == asset and r.byte_range and r.byte_range != "bytes=0-0"]
    report.add(
        AuditArea.PARALLEL,
        "bundle fetched as HTTP range requests",
        len(bundle) >= 2,
        f"{len(bundle)} ranged GETs of {asset}",
    )
    peak = overlap([(r.start, r.end) for r in bundle])
    report.add(AuditArea.PARALLEL, "bundle ranges in flight at once", peak >= 2, f"peak {peak} concurrent")
    # The bundle's own .sha256 decides whether the bundle is needed at all, so it may come
    # first; anything else (the zstd helper and its checksum) has no reason to wait. A small
    # file can finish before the first range starts, so "not queued" means it started before
    # the bundle's last range ended.
    others = [r for r in gets if r.path not in (asset, f"{asset}.sha256")]
    bundle_done = max((b.end for b in bundle), default=0.0)
    queued = [r for r in others if r.start >= bundle_done]
    report.add(
        AuditArea.PARALLEL,
        "independent downloads don't wait for the bundle",
        not queued,
        f"{len(others) - len(queued)}/{len(others)} of {sorted({r.path for r in others})} started before the bundle finished"
        if others else "no independent downloads on this platform",
    )
    if rows:
        t0 = rows[0].start
        report.details.append(
            "<details><summary>request timeline (range server)</summary>\n\n```\n"
            + "\n".join(f"{r.start - t0:8.3f}s → {r.end - t0:8.3f}s  {r.method} {r.path} {r.byte_range}" for r in rows)
            + "\n```\n</details>"
        )


def check_signatures(report: Report, tree: Path, label: str) -> None:
    if WINDOWS:
        ps = (
            "$ErrorActionPreference='Stop'; Get-ChildItem -LiteralPath $env:AUDIT_TREE -Recurse -File "
            "| Where-Object { $_.Extension -in '.exe','.dll','.pyd' } | Get-AuthenticodeSignature | "
            "ForEach-Object { [pscustomobject]@{ Path = $_.Path; Status = [string]$_.Status; "
            "Signer = if ($_.SignerCertificate) { $_.SignerCertificate.Subject } else { '' } } } "
            "| ConvertTo-Json -Compress"
        )
        proc_env = _env.child_env(values={EnvKey.AUDIT_TREE: str(tree)})
        out = _env.run_with_env(
            ["powershell", "-NoProfile", "-Command", ps],
            proc_env,
            capture_output=True, text=True, timeout=1200, check=True,
        ).stdout.strip() or "[]"
        raw_items = json.loads(out)
        raw_list = raw_items if isinstance(raw_items, list) else [raw_items]
        items = [PeSignatureRecord.from_json(item) for item in raw_list if isinstance(item, Mapping)]
        bad = [item for item in items if not item.is_valid]
        signers = sorted({re.sub(r",.*", "", item.signer) for item in items if item.signer})
        report.add(
            AuditArea.SIGNED,
            f"{label}: Authenticode Valid on every PE",
            bool(items) and not bad,
            f"{len(items) - len(bad)}/{len(items)} valid; signers: {', '.join(signers) or '-'}",
        )
        if bad:
            report.details.append(
                f"<details><summary>{label}: {len(bad)} PE files not Valid</summary>\n\n```\n"
                + "\n".join(f"{item.raw_status:>14}  {Path(item.path).relative_to(tree)}" for item in bad[:300])
                + "\n```\n</details>"
            )
        return
    found = macho_signatures.scan(tree)
    weak: list[str] = []
    for path, kind in found.items():
        info = subprocess.run(
            ["codesign", "-dv", "--verbose=2", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
        ).stderr
        verify = subprocess.run(
            ["codesign", "--verify", "--strict", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
        )
        authority = re.search(r"^Authority=(.*)$", info, re.MULTILINE)
        if not (authority and authority.group(1).startswith("Developer ID Application") and verify.returncode == 0):
            why = (
                "unsigned" if "not signed" in info
                else ("adhoc" if "Signature=adhoc" in info
                      else (authority.group(1) if authority else kind.value))
            )
            if verify.returncode:
                why += f"; verify: {verify.stderr.strip().splitlines()[-1] if verify.stderr.strip() else 'failed'}"
            weak.append(f"{why:>12}  {path.relative_to(tree)}")
    report.add(
        AuditArea.SIGNED,
        f"{label}: Developer ID signature on every Mach-O",
        bool(found) and not weak,
        f"{len(found) - len(weak)}/{len(found)} Developer ID",
    )
    if weak:
        report.details.append(
            f"<details><summary>{label}: {len(weak)} Mach-O files without a valid Developer ID signature</summary>\n\n```\n"
            + "\n".join(weak[:300]) + "\n```\n</details>"
        )


def find_runtime(tree: Path, name: str) -> Path | None:
    names = {f"{name}.exe", f"{name}.cmd", name} if WINDOWS else {name}
    for path in tree.rglob("*"):
        if path.name in names and path.is_file() and (WINDOWS or os.access(path, os.X_OK)):
            return path
    return None


def pm_resolution(tree: Path, python: Path, proc_env: _env.EnvMap, names: list[str]) -> dict[str, str | None]:
    """Where Hermes' PM finds each package, asked with the bundle's own interpreter."""
    # -P: `-c` would put the working directory (a checkout, in CI) ahead of the bundle's app/.
    child = _env.child_env(proc_env, values={EnvKey.PYTHONPATH: str(tree / "app")})
    proc = _env.run_with_env(
        [str(python), "-P", "-c", RESOLVE, *names],
        child,
        capture_output=True, text=True, timeout=300, check=False,
    )
    try:
        parsed = json.loads(proc.stdout.strip().splitlines()[-1])
        return parsed if isinstance(parsed, dict) else {}
    except (IndexError, ValueError):
        print(proc.stdout, proc.stderr, sep="\n")
        return {}


def check_contents(
    report: Report,
    tree: Path,
    asset: str,
    shim_log: Path,
    proc_env: _env.EnvMap,
    work: Path,
) -> None:
    report.add(AuditArea.BUNDLED, "release bundle is one .tar.zst", asset.endswith(".tar.zst"), asset)
    python = tree / "python" / ("python.exe" if WINDOWS else "bin/python3")
    if python.exists():
        ver = subprocess.run(
            [str(python), "-c", "import sys; print(sys.version.split()[0])"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
        )
        report.add(
            AuditArea.BUNDLED,
            "Python ships in the bundle",
            ver.returncode == 0,
            f"{python.relative_to(tree)} {ver.stdout.strip()}",
        )
    else:
        report.add(AuditArea.BUNDLED, "Python ships in the bundle", False, f"no {python.relative_to(tree)}")
    required = REQUIRED_RUNTIMES + (WINDOWS_RUNTIMES if WINDOWS else ())
    resolved = pm_resolution(tree, python, proc_env, [spec.package for spec in required])
    for spec in required:
        hit = resolved.get(spec.package)
        inside = hit is not None and Path(hit).resolve().is_relative_to(tree.resolve())
        if inside and hit is not None:
            ver = subprocess.run(
                [hit, "--version"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
            )
            detail = (
                f"{Path(hit).relative_to(tree)}: "
                f"{(ver.stdout or ver.stderr).strip().splitlines()[0] if ver.returncode == 0 else f'exit {ver.returncode}'}"
            )
            ok = ver.returncode == 0
        else:
            detail = (
                f"PM resolves {hit}, outside the bundle"
                if hit else "not in the bundle; Hermes' PM downloads it on first use"
            )
            ok = False
        report.add(AuditArea.BUNDLED, f"{spec.label} ships in the bundle", ok, detail)
    if not WINDOWS:
        report.add(
            AuditArea.BUNDLED,
            "git ships in the bundle",
            None,
            "system git on POSIX by PM's design (pm/packages.py Git)",
        )
    for spec in OPTIONAL_RUNTIMES:
        hit = find_runtime(tree, spec.package)
        report.add(
            AuditArea.BUNDLED,
            f"{spec.label} ships in the bundle (optional)",
            None,
            str(hit.relative_to(tree)) if hit else "not in bundle (pm downloads it when a feature needs it)",
        )
    hermes = tree / "bin" / ("hermes.cmd" if WINDOWS else "hermes")
    code, secs = run([str(hermes), "--version"], proc_env, work / "first-launch.log", timeout=300)
    first = (work / "first-launch.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()
    report.add(
        AuditArea.BUNDLED,
        "first `hermes --version` runs",
        code == 0,
        f"exit {code} in {secs:.1f}s: {first[-1] if first else ''}",
    )
    calls = shim_log.read_text(encoding="utf-8").strip().splitlines() if shim_log.exists() else []
    report.add(
        AuditArea.BUNDLED,
        "no package manager ran during install or first launch",
        not calls,
        "; ".join(calls[:8]) if calls else "none",
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", default="latest")
    ap.add_argument("--work", type=Path, default=Path.cwd() / "audit-work")
    ap.add_argument("--report", type=Path)
    ap.add_argument("--public-installer", action="store_true")
    args = ap.parse_args()
    # Windows consoles default to cp1252; the report has ✅/❌.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    native, target = machine_target()
    report = Report()

    rel = fetch_release(args.version)
    assets = rel.assets
    published = any(f"-{native.value}." in n for n in assets)
    if WINDOWS and published:
        target = native  # install.ps1 picks the native bundle when the release has one (#143)
    report.add(
        AuditArea.BUNDLED,
        f"native {native.value} bundle published",
        published,
        "found" if published else f"no {native.value} asset in {rel.tag_name}; the installer uses {target.value}",
    )
    # Prefer the .tar.zst: a Windows release carries a transitional .zip as well (#141).
    asset = next((n for ext in ("tar.zst", "zip") for n in assets if n.endswith(f"-{target.value}.{ext}")), None)
    if not asset:
        report.add(AuditArea.BUNDLED, f"{target.value} bundle published", False, f"none in {rel.tag_name}")
        return finish(report, args, rel.tag_name, native, target)

    shim_log = work / "package-managers.log"
    shims = make_shims(work, shim_log)
    # HERMES_HOME keeps the first launch off the runner's real profile.
    proc_env = _env.child_env(
        values={
            EnvKey.PATH: f"{shims}{os.pathsep}{_env.require(EnvKey.PATH)}",
            EnvKey.HERMES_HOME: str(work / "hermes-home"),
        }
    )

    # 1. The release install users get.
    code, secs = run(installer_cmd(work / "release-install", version=rel.tag_name), proc_env, work / "install-release.log")
    tail = (work / "install-release.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
    report.add(
        AuditArea.INSTALL,
        f"installer from GitHub release {rel.tag_name}",
        code == 0,
        f"exit {code} in {secs:.0f}s; " + " / ".join(tail),
    )
    tree = work / "release-install" / "current"
    if code == 0:
        check_signatures(report, tree, "installed tree")
        check_contents(report, tree, asset, shim_log, proc_env, work)
    # The parallel unpacker (slim/unpack): when the release publishes one for this target, the
    # installer must have unpacked with it rather than zstd | tar.
    unpacker = next(
        (n for n in assets if n.startswith(f"hermes-slim-unpack-{target.value}") and not n.endswith(".sha256")),
        None,
    )
    log = (work / "install-release.log").read_text(encoding="utf-8", errors="replace")
    used = next((line.strip() for line in log.splitlines() if line.startswith("unpacked ")), "")
    report.add(
        AuditArea.UNPACK,
        "bundle unpacked by hermes-slim-unpack (parallel decode + writes)",
        bool(used) if unpacker else None,
        used or (
            f"{unpacker} published but not used"
            if unpacker else f"no hermes-slim-unpack-{target.value} in {rel.tag_name}"
        ),
    )

    # 2. The same files through the range server, to see what ran in parallel.
    mirror = work / "mirror"
    # Both Windows targets unpack with the x64 helper (no ARM64 zstd build upstream).
    helper = "zstd-win32-x64" if WINDOWS else f"zstd-{target.value}"
    mirror_assets = [asset, f"{asset}.sha256"]
    frame_index = f"{asset}.frames"
    if frame_index in assets:
        mirror_assets.append(frame_index)
    mirror_assets.extend(n for n in assets if n.startswith((helper, f"hermes-slim-unpack-{target.value}")))
    for name in mirror_assets:
        download(assets[name], mirror / name)
    # The helper runs on the user's machine before anything in the bundle: it must be signed too.
    if MACOS or WINDOWS:
        prefixes = ("zstd-darwin", "hermes-slim-unpack-darwin") if MACOS else (helper, "hermes-slim-unpack-win32")
        helpers = [n for n in assets if n.startswith(prefixes) and not n.endswith(".sha256")]
        for name in helpers:
            download(assets[name], work / "helpers" / name)
        if helpers:
            check_signatures(report, work / "helpers", "zstd and unpack helpers")
    server = subprocess.Popen(
        [sys.executable, str(SLIM / "tests" / "range_server.py"), str(mirror)],
        stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    )
    try:
        assert server.stdout is not None
        port = int(server.stdout.readline())
        code, secs = run(
            installer_cmd(work / "mirror-install", archive=f"http://127.0.0.1:{port}/{asset}"),
            without_zstd(proc_env),
            work / "install-mirror.log",
        )
        lines = (work / "install-mirror.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()
        tail = lines[-2:]
        report.add(
            AuditArea.INSTALL,
            "installer against the range server",
            code == 0,
            f"exit {code} in {secs:.0f}s; " + " / ".join(tail),
        )
        streamed = next((line for line in lines if line.startswith("unpacked ") and "(streamed)" in line), "")
        report.add(
            AuditArea.UNPACK,
            "mirror install streamed through hermes-slim-unpack",
            code == 0 and bool(streamed) if frame_index in assets else None,
            streamed or (
                f"{frame_index} published but streaming did not complete"
                if frame_index in assets else f"no {frame_index} in {rel.tag_name}"
            ),
        )
    finally:
        server.terminate()
    check_downloads(report, mirror / "timing.log", asset)

    if args.public_installer:
        pub = work / "public-install"
        if WINDOWS:
            cmd = [
                "powershell", "-NoProfile", "-Command",
                f"& ([scriptblock]::Create((irm https://hermes-slim.com/windows/install.ps1))) -Dir '{pub}' -NoSetup",
            ]
        else:
            sub = "macos" if MACOS else "linux"
            cmd = ["sh", "-c", f"curl -fsSL https://hermes-slim.com/{sub}/install.sh | sh -s -- --dir '{pub}' --no-setup"]
        code, secs = run(cmd, proc_env, work / "install-public.log")
        tail = (work / "install-public.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-2:]
        report.add(
            AuditArea.INSTALL,
            "public one-liner from hermes-slim.com",
            code == 0,
            f"exit {code} in {secs:.0f}s; " + " / ".join(tail),
        )

    return finish(report, args, rel.tag_name, native, target)


def finish(report: Report, args, tag: str, native: PlatformTarget, target: PlatformTarget) -> int:
    title = (
        f"hermes-slim install audit — {tag} on {platform.system()} {platform.machine()} "
        f"(native {native.value}, installs {target.value})"
    )
    md = report.markdown(title)
    if args.report:
        with args.report.open("a", encoding="utf-8") as f:
            f.write(md)
    print(md)
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
