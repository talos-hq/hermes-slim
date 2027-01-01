#!/usr/bin/env python3
"""End-to-end smoke test of a built bundle, the way a client would use it.

    python slim/smoke_test.py dist/hermes-slim-<rev>-<target>.tar.gz

Unpacks into a fresh directory, runs hermes-slim-setup non-interactively
against a throwaway HERMES_HOME, and checks that:
  1. the bundled interpreter imports every compiled dependency,
  2. config.yaml/.env hold the OpenRouter autofill,
  3. the gateway starts and answers /health,
  4. computer use is baked in: the bundled cua-driver meets the runtime contract, and on Linux
     (Xvfb + xterm on PATH) list_windows + a screenshot work through Hermes' tool layer,
  5. Hermes' PM resolves node, npm, ripgrep and py-spy (and git on Windows) inside the bundle's
     pm-store and each runs, so a client never downloads them (#142),
  6. (optional, OPENROUTER_API_KEY set) the model answers a real prompt.
Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

try:
    from slim import _env
    from slim._env import EnvKey
except ImportError:
    import _env
    from _env import EnvKey

COMPILED = [
    "cryptography.hazmat.bindings._rust", "pydantic_core", "jiter", "markupsafe", "charset_normalizer",
    "httptools", "watchfiles", "psutil", "PIL.Image", "pillow_heif", "ruamel.yaml", "websockets",
    "aiohttp", "telegram", "mcp",
]
FAKE_KEY = "sk-or-v1-" + "0" * 64


@dataclass(frozen=True)
class SetupOutput:
    first_name: str
    last_name: str
    gateway_status: str

    @classmethod
    def parse_json(cls, line: str) -> SetupOutput:
        raw = json.loads(line)
        if not isinstance(raw, Mapping):
            raise ValueError(f"unexpected setup JSON output: {raw!r}")
        gateway = raw.get("gateway")
        gw_status = str(gateway.get("status") or "") if isinstance(gateway, Mapping) else ""
        return cls(
            first_name=str(raw.get("first_name") or ""),
            last_name=str(raw.get("last_name") or ""),
            gateway_status=gw_status,
        )


def step(msg: str) -> None:
    print(f"\n=== {msg}", flush=True)


PM_TOOLS = """
import json, os, subprocess, sys, pm
tools = ["node", "npm", "ripgrep", "py-spy"] + (["git"] if os.name == "nt" else [])
for name in tools:
    found = pm.installed_package(name)
    binary = found.binary if found else None
    if binary is None or not binary.resolve().is_relative_to(os.path.realpath(sys.argv[1])):
        sys.exit(f"PM resolves {name} to {binary}, not inside the bundle: a client would download it")
    out = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=120, check=True, env=pm.env_for(name))
    print(name, binary.relative_to(os.path.realpath(sys.argv[1])), out.stdout.strip().splitlines()[0])
"""


def pm_tools_smoke(bundle: Path, py: Path, proc_env: _env.EnvMap) -> None:
    # -P: never import a pm from the working directory instead of the bundle's app/.
    child = _env.child_env(proc_env, values={EnvKey.PYTHONPATH: str(bundle / "app")})
    _env.run_with_env([str(py), "-P", "-c", PM_TOOLS, str(bundle)], child, check=True, timeout=600)


def computer_use_smoke(bundle: Path, py: Path, proc_env: _env.EnvMap) -> None:
    """The baked-in driver meets Hermes' runtime contract (every target that has one); on Linux with
    Xvfb + xterm on PATH, list_windows and a screenshot go through Hermes' computer_use tool layer
    (slim/computer_use_smoke.py) against a private X display. musl bundles carry no driver."""
    script = [str(py), str(bundle / "app" / "slim" / "computer_use_smoke.py"), "--bundle", str(bundle)]
    run_env = _env.child_env(
        proc_env,
        values={EnvKey.PYTHONPATH: str(bundle / "app"), EnvKey.HERMES_SLIM: "1"},
    )
    if not (bundle / "tools" / "cua-driver").is_dir():
        print("no bundled cua-driver (no build for this target); skipped")
        return
    xvfb, xterm = shutil.which("Xvfb"), shutil.which("xterm")
    if not (sys.platform.startswith("linux") and xvfb and xterm):
        _env.run_with_env([*script, "--contract-only"], run_env, check=True, timeout=300)
        return
    display, title = ":93", "hermes-cua-smoke"
    server = subprocess.Popen(
        [xvfb, display, "-screen", "0", "1280x1024x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    client = None
    try:
        x_env = _env.child_env(
            run_env,
            remove=(EnvKey.WAYLAND_DISPLAY, EnvKey.XAUTHORITY),
            values={EnvKey.DISPLAY: display},
        )
        client = _start_x_client([xterm, "-T", title, "-e", "sleep", "300"], x_env)
        _env.run_with_env([*script, "--expect-window", title], x_env, check=True, timeout=300)
    finally:
        for proc in (client, server):
            if proc is not None:
                proc.terminate()
                proc.wait(timeout=30)


def _start_x_client(argv: list[str], proc_env: _env.EnvMap) -> subprocess.Popen:
    """Start an X client once the fresh Xvfb accepts connections (a client started first just exits)."""
    deadline = time.monotonic() + 30
    while True:
        proc = _env.popen_with_env(argv, proc_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            return proc  # still running: it connected and mapped its window
        if time.monotonic() > deadline:
            raise AssertionError(f"{argv[0]} could not connect to {proc_env.get_key(EnvKey.DISPLAY)}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("archive", type=Path)
    ap.add_argument("--port", type=int, default=8642)
    ap.add_argument(
        "--record-imports",
        type=Path,
        help="write sorted imported module names (sys.modules) for the precompile union (#131)",
    )
    args = ap.parse_args()

    root = Path(tempfile.mkdtemp(prefix="hermes-slim-smoke-"))
    windows = os.name == "nt"
    bundle = root / "hermes-slim"
    # The release's parallel unpacker (slim/unpack), when this build made one: the installers
    # use it whenever it sits beside a local archive, so the smoke test installs through them.
    unpacker = sorted(args.archive.parent.glob("hermes-slim-unpack-*"))
    unpacker = [u for u in unpacker if not u.name.endswith(".sha256")]
    if args.archive.suffix == ".zip":
        with zipfile.ZipFile(args.archive) as zf:
            zf.extractall(root)
    elif windows or unpacker:
        # Unpack the way users do: through the installer, with the release's unpacker (or,
        # on Windows without one, zstd-win32-x64.exe and tar.exe) beside the archive.
        here = Path(__file__).resolve().parent
        # With the unpacker and the bundle's frame index, install the way a release does: over
        # HTTP (slim/tests/range_server.py serving this directory), streamed, so download,
        # frame checks, decode and file writes are exercised together on every OS.
        frames = args.archive.with_name(f"{args.archive.name}.frames")
        stream = bool(unpacker) and frames.exists()
        server = None
        source = str(args.archive)
        if stream:
            # Served from a directory of its own: the server writes its logs where it serves.
            served = root / "served"
            served.mkdir()
            for f in [
                args.archive,
                *args.archive.parent.glob(f"{args.archive.name}.*"),
                *args.archive.parent.glob("hermes-slim-unpack-*"),
            ]:
                try:
                    os.link(f, served / f.name)
                except OSError:
                    shutil.copyfile(f, served / f.name)
            server = subprocess.Popen(
                [sys.executable, str(here / "tests" / "range_server.py"), str(served)],
                stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            )
            assert server.stdout is not None
            source = f"http://127.0.0.1:{int(server.stdout.readline())}/{args.archive.name}"
        if windows:
            cmd = [
                "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(here / "install.ps1"),
                "-Archive", source, "-Dir", str(root / "install"), "-NoSetup",
            ]
        else:
            cmd = ["sh", str(here / "install.sh"), "--archive", source, "--dir", str(root / "install"), "--no-setup"]
        install_env = _env.child_env(values={EnvKey.HOME: str(root / "install-home")})
        try:
            installed = _env.run_with_env(cmd, install_env, capture_output=True, text=True, timeout=1800, check=False)
        finally:
            if server:
                server.terminate()
        print(installed.stdout + installed.stderr, flush=True)
        installed.check_returncode()
        output = installed.stdout + installed.stderr
        if unpacker and "unpacked " not in output:
            raise SystemExit(f"{unpacker[0].name} sits beside the archive but the installer did not unpack with it")
        if stream and "(streamed)" not in output:
            raise SystemExit("the bundle has a frame index but the installer did not stream it")
        bundle = root / "install" / "current"
    else:
        # .tar.zst: GNU tar (with zstd on PATH) and bsdtar both pick the codec from the suffix.
        subprocess.run(["tar", "-xf", str(args.archive), "-C", str(root)], check=True)
    py = bundle / "python" / ("python.exe" if windows else "bin/python3")
    setup = bundle / "bin" / ("hermes-slim-setup.cmd" if windows else "hermes-slim-setup")
    hermes = bundle / "bin" / ("hermes.cmd" if windows else "hermes")
    home = root / "home"
    real_key = _env.get_str(EnvKey.OPENROUTER_API_KEY).strip()
    proc_env = _env.child_env(
        remove=(EnvKey.OPENROUTER_API_KEY, EnvKey.PYTHONPATH, EnvKey.PYTHONHOME),
        values={EnvKey.HERMES_HOME: str(home), EnvKey.HERMES_NONINTERACTIVE: "1"},
    )

    step("compiled imports")
    if args.record_imports:
        args.record_imports.parent.mkdir(parents=True, exist_ok=True)
        import_env = _env.child_env(proc_env, values={EnvKey.PYTHONPATH: str(bundle / "app")})
        _env.run_with_env(
            [
                str(py), "-c",
                f"import importlib, pathlib, sys; [importlib.import_module(m) for m in {COMPILED!r}]; "
                f"import run_agent, cli, gateway.run; "
                f"pathlib.Path({str(args.record_imports)!r}).write_text('\\n'.join(sorted(sys.modules)) + '\\n'); "
                f"print('ok')",
            ],
            import_env,
            check=True,
            timeout=300,
        )
    else:
        _env.run_with_env(
            [str(py), "-c", f"import importlib; [importlib.import_module(m) for m in {COMPILED!r}]; print('ok')"],
            proc_env,
            check=True,
        )

    step("OpenSSL loads its legacy provider without a warning")
    _env.run_with_env(
        [
            str(py), "-W", "error", "-c",
            "import ssl; from cryptography.hazmat.bindings._rust import openssl; "
            "assert openssl._legacy_provider_loaded; print(openssl.openssl_version_text())",
        ],
        proc_env,
        check=True,
    )

    step("computer use: bundled cua-driver")
    computer_use_smoke(bundle, py, proc_env)

    step("bundled tools resolve through PM")
    pm_tools_smoke(bundle, py, proc_env)

    step("hermes --version")
    _env.run_with_env([str(hermes), "--version"], proc_env, check=True, timeout=300)

    step("desktop & webapp sources included")
    for rel in (
        "apps/desktop/package.json", "apps/desktop/scripts/build-webapp.mjs",
        "apps/shared/package.json", "web/package.json", "ui-tui/package.json",
    ):
        assert (bundle / "app" / rel).is_file(), f"missing {rel} in installed bundle"
    desktop_probe = _env.run_with_env(
        [str(hermes), "desktop", "--skip-build"],
        proc_env,
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert "Desktop GUI source not found" not in (desktop_probe.stdout + desktop_probe.stderr), desktop_probe

    step("validation rejects bad input")
    bad = _env.run_with_env(
        [
            str(setup), "--non-interactive", "--first-name", "  ", "--last-name", "X",
            "--openrouter-key", FAKE_KEY, "--no-gateway", "--json",
        ],
        proc_env,
        capture_output=True, text=True, check=False,
    )
    assert bad.returncode == 2 and "first name is required" in bad.stderr, bad

    step("non-interactive setup + gateway")
    proc = _env.run_with_env(
        [
            str(setup), "--non-interactive", "--first-name", "  Ada ", "--last-name", " Love lace",
            "--openrouter-key", real_key or FAKE_KEY, "--api-port", str(args.port), "--json",
            *([] if real_key else ["--skip-online-checks"]),
        ],
        proc_env,
        capture_output=True, text=True, timeout=600, check=False,
    )
    print(proc.stdout, proc.stderr)
    log = home / "logs" / "slim-gateway.log"
    if proc.returncode and log.exists():
        print(log.read_text(encoding="utf-8", errors="replace")[-8000:])
    assert proc.returncode == 0, "setup failed"
    summary = SetupOutput.parse_json(proc.stdout.strip().splitlines()[-1])
    assert summary.first_name == "Ada" and summary.last_name == "Lovelace", summary
    assert summary.gateway_status == "ok", summary

    step("config contents")
    cfg = (home / "config.yaml").read_text(encoding="utf-8")
    for needle in ("provider: openrouter", "deepseek/deepseek-v4.1-flash", "https://openrouter.ai/api/v1"):
        assert needle in cfg, f"{needle!r} missing from config.yaml"
    dotenv = (home / ".env").read_text(encoding="utf-8")
    assert "OPENROUTER_API_KEY=" in dotenv and "HERMES_SLIM=1" in dotenv, dotenv

    step("Nous hidden from provider pickers")
    picker_env = _env.child_env(
        proc_env,
        values={EnvKey.PYTHONPATH: str(bundle / "app"), EnvKey.HERMES_SLIM: "1"},
    )
    listed = _env.run_with_env(
        [
            str(py), "-c",
            "from hermes_cli.models_catalog_static import listed_canonical_providers as l; "
            "print(','.join(getattr(p, 'slug', None) or getattr(p, 'name', None) or str(p) for p in l()))",
        ],
        picker_env,
        capture_output=True, text=True, check=True,
    ).stdout
    print(listed)
    assert "openrouter" in listed and "nous" not in listed.split(","), listed

    if real_key:
        step("live model round-trip")
        out = _env.run_with_env(
            [str(hermes), "-z", "Reply with exactly: PONG"],
            proc_env,
            capture_output=True, text=True, timeout=300, check=False,
        )
        print(out.stdout[-2000:], out.stderr[-2000:])
        assert "PONG" in out.stdout, "model did not answer"

    step("stop gateway")
    _env.run_with_env([str(hermes), "gateway", "stop"], proc_env, timeout=120, check=False)
    print("\nSMOKE TEST PASSED")
    shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
