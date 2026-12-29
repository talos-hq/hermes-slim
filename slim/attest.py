"""Local prooft + soldr paired attestation runner for hermes-slim.

    python -m slim.attest                 run every lane and stamp HEAD with prooft
    python -m slim.attest python-check    run only named lane(s)
    python -m slim.attest --list          list lanes and their commands
    python -m slim.attest --exec LANE     execute one lane's steps directly

Each lane runs the exact check suite corresponding to its gate(s) in
``ci-attestations.yml``:

- ``python-check``: repo code-health + lint checks (``scripts/check`` + ``ruff``)
- ``slim-unit``: ``slim/tests`` unittest suite
- ``rust-unpack``: ``soldr lint rust --check`` (porcelain JSON verified: fmt + clippy)
  and ``soldr cargo test --locked`` in ``slim/unpack``
- ``rust-desktop``: ``soldr lint rust --check`` (fmt + clippy) and ``soldr cargo test --locked``
  in ``apps/desktop-native``

Passed lane proofs are saved via ``prooft emit`` into ``<git-common-dir>/prooft-ledger/``
and replayed via ``prooft apply`` whenever a lane's declared ``inputs`` are unchanged.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parent.parent
POLICY = ROOT / "ci-attestations.yml"
LEDGER_DIRNAME = "prooft-ledger"
HEALTH_CHECKS = (
    "health,footguns,shebangs,no-tmp,detached-spawns,config-writers,"
    "config-readers,os-marker-fakes,agents-md,case-collisions,lazy-deps,blob-size"
)


@dataclass(frozen=True)
class Step:
    argv: tuple[str, ...]
    cwd: str = "."
    env: tuple[tuple[str, str], ...] = ()
    soldr_lint_steps: tuple[str, ...] = ()


def _python_bin() -> str:
    for candidate in (ROOT / ".venv/Scripts/python.exe", ROOT / ".venv/bin/python"):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _ruff_bin() -> str | None:
    for candidate in (ROOT / ".venv/Scripts/ruff.exe", ROOT / ".venv/bin/ruff"):
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ruff")


def _changed_python_files(root: Path = ROOT) -> list[str]:
    """Python files changed relative to origin/main (or HEAD~1), plus slim/."""
    res = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=ACMR", "origin/main...HEAD", "--", "*.py"],
        cwd=root, capture_output=True, text=True, check=False, timeout=30,
    )
    paths = [p.strip() for p in res.stdout.splitlines() if p.strip() and (root / p.strip()).is_file()]
    if "slim" not in paths and (root / "slim").is_dir():
        paths.append("slim")
    return sorted(set(paths))


def lanes(python: str | None = None, root: Path = ROOT) -> dict[str, tuple[Step, ...]]:
    py = python or _python_bin()
    python_check_steps: list[Step] = [
        Step((py, "scripts/check", "--only", HEALTH_CHECKS)),
    ]
    ruff = _ruff_bin()
    if ruff:
        targets = _changed_python_files(root)
        if targets:
            python_check_steps.append(Step((ruff, "check", *targets)))

    return {
        "python-check": tuple(python_check_steps),
        "slim-unit": (
            Step((py, "-m", "unittest", "discover", "-s", "slim/tests", "-v")),
        ),
        "rust-unpack": (
            Step(
                ("soldr", "lint", "rust", "--check"),
                cwd="slim/unpack",
                env=(("SOLDR_PORCELAIN", "1"),),
                soldr_lint_steps=("fmt", "clippy"),
            ),
            Step(("soldr", "cargo", "test", "--locked", "--", "--quiet"), cwd="slim/unpack"),
        ),
        "rust-desktop": (
            Step(
                ("soldr", "lint", "rust", "--check"),
                cwd="apps/desktop-native",
                env=(("SOLDR_PORCELAIN", "1"),),
                soldr_lint_steps=("fmt", "clippy"),
            ),
            Step(("soldr", "cargo", "test", "--locked"), cwd="apps/desktop-native"),
        ),
    }


def parse_soldr_porcelain(output: str, required_steps: Sequence[str]) -> str | None:
    """Validate a `SOLDR_PORCELAIN=1 soldr lint` run; return error message or None."""
    payload = None
    for line in reversed(output.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                candidate = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(candidate, dict) and (
                candidate.get("command") == "soldr lint"
                or ("schema_version" in candidate and "status" in candidate and "exit_code" in candidate)
            ):
                payload = candidate
                break
    if payload is None:
        return "soldr lint emitted no porcelain JSON summary"
    if payload.get("exit_code") != 0 or payload.get("status") not in ("ok", "passed"):
        return f"soldr lint reported status={payload.get('status')!r} exit_code={payload.get('exit_code')!r}"
    steps = payload.get("steps")
    if isinstance(steps, list):
        passed = {
            step.get("name")
            for step in steps
            if isinstance(step, dict) and step.get("ok") is True
        }
        missing = [name for name in required_steps if name not in passed]
        if missing:
            return f"soldr lint did not prove required step(s): {', '.join(missing)}"
    return None


def exec_lane(name: str, steps: Sequence[Step], *, root: Path = ROOT) -> int:
    for step in steps:
        env = dict(os.environ)
        env.update(step.env)
        print(f"+ [{name}] ({step.cwd}) {' '.join(step.argv)}", flush=True)
        if step.soldr_lint_steps:
            proc = subprocess.run(
                list(step.argv), cwd=root / step.cwd, env=env,
                capture_output=True, text=True, check=False, timeout=900,
            )
            combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
            if combined.strip():
                print(combined.strip(), flush=True)
            if proc.returncode != 0:
                return proc.returncode
            problem = parse_soldr_porcelain(combined, step.soldr_lint_steps)
            if problem:
                print(f"attest: lane {name}: {problem}", file=sys.stderr)
                return 1
        else:
            proc = subprocess.run(
                list(step.argv), cwd=root / step.cwd, env=env,
                check=False, timeout=1200,
            )
            if proc.returncode != 0:
                return proc.returncode
    return 0


def ledger_dir(root: Path = ROOT) -> Path:
    out = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=root, capture_output=True, text=True, check=True, timeout=30,
    ).stdout.strip()
    common = Path(out)
    return (common if common.is_absolute() else root / common).resolve() / LEDGER_DIRNAME


def _prooft_bin() -> str | None:
    return shutil.which("prooft")


def _try_apply_cached(prooft: str, lane: str, bundle_path: Path, root: Path) -> bool:
    if not bundle_path.is_file():
        return False
    res = subprocess.run(
        [prooft, "-C", str(root), "apply", str(bundle_path)],
        capture_output=True, text=True, check=False, timeout=60,
    )
    if res.returncode == 0 and "applied " in (res.stdout or ""):
        print(f"attest: lane {lane} reused from ledger ({bundle_path.name})", flush=True)
        return True
    return False


def _save_to_ledger(prooft: str, lane: str, bundle_path: Path, root: Path) -> None:
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [prooft, "-C", str(root), "emit", "HEAD"],
        capture_output=True, text=True, check=False, timeout=60,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return
    try:
        data = json.loads(res.stdout)
    except ValueError:
        return
    if isinstance(data, dict) and isinstance(data.get("attestations"), list):
        filtered = [a for a in data["attestations"] if a.get("lane") == lane]
        if filtered:
            data["attestations"] = filtered
            bundle_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            return
    bundle_path.write_text(res.stdout, encoding="utf-8")


def attest(
    selected: Sequence[str] | None = None,
    *,
    root: Path = ROOT,
    no_cache: bool = False,
) -> int:
    prooft = _prooft_bin()
    table = lanes(root=root)
    names = list(selected) if selected else list(table)
    unknown = [n for n in names if n not in table]
    if unknown:
        print(f"attest: unknown lane(s): {', '.join(unknown)}; known: {', '.join(table)}", file=sys.stderr)
        return 2

    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=root, capture_output=True, text=True, check=True, timeout=30,
    ).stdout.strip()
    if dirty:
        print("attest: dirty tree: commit first, prooft attests commits", file=sys.stderr)
        return 2

    py = _python_bin()
    cache = ledger_dir(root)
    failed: list[str] = []
    for name in names:
        bundle_path = cache / f"{name}.json"
        if prooft and not no_cache and _try_apply_cached(prooft, name, bundle_path, root):
            continue
        started = time.monotonic()
        if prooft:
            code = subprocess.run(
                [prooft, "-C", str(root), "run", name, "--", py, "-m", "slim.attest", "--exec", name],
                cwd=root, check=False, timeout=1800,
            ).returncode
        else:
            code = exec_lane(name, table[name], root=root)
        secs = int(time.monotonic() - started)
        if code != 0:
            print(f"attest: lane {name} FAILED (exit {code}) in {secs}s", file=sys.stderr)
            failed.append(name)
        else:
            print(f"attest: lane {name} passed in {secs}s", flush=True)
            if prooft:
                _save_to_ledger(prooft, name, bundle_path, root)

    if prooft:
        subprocess.run([prooft, "-C", str(root), "verify"], cwd=root, check=False, timeout=60)
    else:
        print("attest: prooft CLI not installed on PATH; ran local checks without stamping trailers", file=sys.stderr)
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    table = lanes()
    if args == ["--list"]:
        for name, steps in table.items():
            print(name)
            for s in steps:
                print(f"  ({s.cwd}) {' '.join(s.argv)}")
        return 0
    if args[:1] == ["--exec"]:
        if len(args) != 2 or args[1] not in table:
            print(f"usage: python -m slim.attest --exec {{{','.join(table)}}}", file=sys.stderr)
            return 2
        return exec_lane(args[1], table[args[1]])
    no_cache = "--no-cache" in args
    selected = [a for a in args if a != "--no-cache"]
    return attest(selected or None, no_cache=no_cache)


if __name__ == "__main__":
    sys.exit(main())
