"""`./lint`: unified fork-owned lint (`soldr lint` Rust + `ruff` Python) with `zccache fp`.

    ./lint                  run Rust (slim/unpack) + Python (slim/) lint with zccache fp cache
    ./lint --no-cache       ignore zccache fp cache and run every check
    ./lint --fix            allow auto-formatting / auto-fixes (skips fp cache write)
    ./lint --rust-only      run only `soldr lint rust` on slim/unpack
    ./lint --python-only    run only `ruff check` on slim/

Exit codes: 0 clean (or fp cache hit), 1 lint failure, 2 usage/missing tool.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Sequence

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE = Path(".cache/soldr-lint-fp.json")
FP_INCLUDES = (
    "slim/**/*.py",
    "slim/unpack/**/*.rs",
    "slim/unpack/Cargo.toml",
    "slim/unpack/Cargo.lock",
    "slim/unpack/rust-toolchain.toml",
    "ruff.toml",
)
FP_EXCLUDES = ("target", "__pycache__", ".ruff_cache", ".cache")


def _ruff_cmd(root: Path = ROOT) -> list[str] | None:
    for candidate in (root / ".venv/Scripts/ruff.exe", root / ".venv/bin/ruff"):
        if candidate.is_file():
            return [str(candidate)]
    found = shutil.which("ruff")
    if found:
        return [found]
    uvx = shutil.which("uvx")
    if uvx:
        return [uvx, "ruff"]
    return None


def fp_check_argv(cache_file: Path, root: Path = ROOT) -> list[str]:
    argv = ["zccache", "fp", "--cache-file", str(cache_file), "check", "--root", str(root)]
    for pattern in FP_INCLUDES:
        argv.extend(["--include", pattern])
    for pattern in FP_EXCLUDES:
        argv.extend(["--exclude", pattern])
    return argv


def fp_mark_argv(cache_file: Path, ok: bool) -> list[str]:
    action = "mark-success" if ok else "mark-failure"
    return ["zccache", "fp", "--cache-file", str(cache_file), action]


def _run_cmd(argv: Sequence[str], cwd: Path) -> int:
    print(f"./lint: ({cwd.relative_to(ROOT) if cwd != ROOT else '.'}) {' '.join(argv)}", flush=True)
    return subprocess.run(list(argv), cwd=cwd, check=False, timeout=900).returncode


def _run_quiet(argv: Sequence[str], cwd: Path) -> int:
    return subprocess.run(
        list(argv),
        cwd=cwd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=60,
    ).returncode


def run_lint(
    *,
    root: Path = ROOT,
    cache_file: Path | None = None,
    no_cache: bool = False,
    fix: bool = False,
    rust: bool = True,
    python: bool = True,
    runner: Callable[[Sequence[str], Path], int] = _run_cmd,
    fp_runner: Callable[[Sequence[str], Path], int] = _run_quiet,
    which: Callable[[str], str | None] = shutil.which,
) -> int:
    started = time.monotonic()
    resolved_cache = (root / DEFAULT_CACHE) if cache_file is None else cache_file
    if not resolved_cache.is_absolute():
        resolved_cache = root / resolved_cache

    use_fp = (not no_cache) and (not fix) and rust and python and bool(which("zccache"))
    if use_fp:
        resolved_cache.parent.mkdir(parents=True, exist_ok=True)
        fp_rc = fp_runner(fp_check_argv(resolved_cache, root), root)
        if fp_rc == 1:
            elapsed = time.monotonic() - started
            print(f"./lint: up to date (zccache fp hit in {elapsed:.3f}s)", flush=True)
            return 0

    rc = 0
    if rust:
        if not which("soldr"):
            print("./lint: soldr not found on PATH", file=sys.stderr)
            rc = 2
        else:
            rust_cmd = ["soldr", "lint", "rust"] if fix else ["soldr", "lint", "rust", "--check"]
            rc = runner(rust_cmd, root / "slim/unpack")

    if rc == 0 and python:
        ruff = _ruff_cmd(root) if which is shutil.which else ([which("ruff")] if which("ruff") else None)
        if not ruff:
            print("./lint: ruff not found (install ruff or uvx)", file=sys.stderr)
            rc = 2
        else:
            py_cmd = [*ruff, "check", "--config", str(root / "ruff.toml")]
            if fix:
                py_cmd.append("--fix")
            py_cmd.append("slim")
            rc = runner(py_cmd, root)

    if use_fp:
        fp_runner(fp_mark_argv(resolved_cache, rc == 0), root)

    elapsed = time.monotonic() - started
    status = "passed" if rc == 0 else f"FAILED (exit {rc})"
    print(f"./lint: {status} in {elapsed:.2f}s", file=sys.stderr if rc else sys.stdout, flush=True)
    return rc


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="./lint", description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--no-cache", action="store_true", help="skip zccache fp cache check")
    ap.add_argument("--fix", action="store_true", help="apply safe auto-fixes (rustfmt + ruff --fix)")
    ap.add_argument("--rust-only", action="store_true", help="run only Rust lint (slim/unpack)")
    ap.add_argument("--python-only", action="store_true", help="run only Python lint (slim/)")
    ap.add_argument("--cache-file", type=Path, default=None, help="override zccache fp cache file path")
    ns = ap.parse_args(argv)
    if ns.rust_only and ns.python_only:
        ap.error("--rust-only and --python-only are mutually exclusive")
    return run_lint(
        cache_file=ns.cache_file,
        no_cache=ns.no_cache,
        fix=ns.fix,
        rust=not ns.python_only,
        python=not ns.rust_only,
    )


if __name__ == "__main__":
    sys.exit(main())
