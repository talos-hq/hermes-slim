"""`./push`: rebase onto origin/main, attest HEAD with prooft + soldr, push, and open/reuse PR.

    ./push                  fetch + rebase origin/main, run all attestation lanes, push, open PR
    ./push --lane L         run only the named attestation lane(s) (repeatable)
    ./push --no-rebase      skip rebasing onto origin/main
    ./push --no-attest      push without running attestations (escape hatch)
    ./push --no-pr          push without opening a PR
    ./push --dry-run        print the planned steps and run nothing

Exit codes: 0 pushed, 1 a step failed, 2 usage, 3 refused (protected/detached branch or dirty tree).
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

ROOT = Path(__file__).resolve().parent.parent
PROTECTED = ("main", "master")
_GITHUB_SLUG = re.compile(r"github\.com[:/](?P<slug>[^/]+/[^/.]+?)(?:\.git)?$")


def origin_repo_slug(remote_url: str) -> str | None:
    match = _GITHUB_SLUG.search(remote_url.strip())
    return match.group("slug") if match else None


@dataclass(frozen=True)
class Step:
    name: str
    argv: tuple[str, ...]


def refusal(branch: str, dirty: bool) -> str | None:
    if not branch or branch == "HEAD":
        return "detached HEAD: switch to a feature branch first"
    if branch in PROTECTED:
        return f"refusing to push {branch}: open a feature branch (git switch -c <name>)"
    if dirty:
        return "dirty tree: commit first, prooft attests commits"
    return None


def plan(
    branch: str,
    *,
    python: str,
    rebase: bool = True,
    attest: bool = True,
    lanes: Sequence[str] = (),
    no_cache: bool = False,
    pr: bool = True,
    base: str = "main",
    repo: str | None = None,
) -> list[Step]:
    steps: list[Step] = []
    if rebase:
        steps.append(Step("fetch", ("git", "fetch", "origin", base)))
        steps.append(Step("rebase", ("git", "rebase", f"origin/{base}")))
    if attest:
        argv: list[str] = [python, "-m", "slim.attest"]
        if no_cache:
            argv.append("--no-cache")
        argv.extend(lanes)
        steps.append(Step("attest", tuple(argv)))
    steps.append(
        Step("push", ("git", "push", "--force-with-lease", "-u", "origin", f"HEAD:refs/heads/{branch}"))
    )
    if pr:
        pr_argv: list[str] = ["gh", "pr", "create", "--fill", "--base", base, "--head", branch]
        if repo:
            pr_argv.extend(["-R", repo])
        steps.append(Step("pr", tuple(pr_argv)))
    return steps


def _out(argv: Sequence[str], root: Path = ROOT) -> tuple[int, str]:
    res = subprocess.run(
        list(argv), cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=60,
    )
    return res.returncode, (res.stdout or "").strip()


def _run_step(argv: Sequence[str]) -> int:
    print(f"./push: $ {shlex.join(argv)}", flush=True)
    return subprocess.run(list(argv), cwd=ROOT, check=False, timeout=1800).returncode


def main(argv: Sequence[str] | None = None, *, run: Callable[[Sequence[str]], int] = _run_step) -> int:
    ap = argparse.ArgumentParser(prog="./push", description=(__doc__ or "").split("\n\n", 1)[0])
    ap.add_argument("--lane", action="append", default=[], help="attest only the named lane(s)")
    ap.add_argument("--no-rebase", action="store_true", help="skip fetch + rebase onto origin/<base>")
    ap.add_argument("--no-attest", action="store_true", help="skip local attestations")
    ap.add_argument("--no-cache", action="store_true", help="ignore cached prooft ledger entries")
    ap.add_argument("--no-pr", action="store_true", help="push without creating a PR")
    ap.add_argument("--base", default="main", help="target base branch (default: main)")
    ap.add_argument("--dry-run", action="store_true", help="print steps without executing")
    ns = ap.parse_args(argv)

    _, branch = _out(["git", "rev-parse", "--abbrev-ref", "HEAD"])
    _, status = _out(["git", "status", "--porcelain", "--untracked-files=no"])
    _, remote_url = _out(["git", "remote", "get-url", "origin"])
    repo = origin_repo_slug(remote_url)
    why = refusal(branch, bool(status))
    if why:
        print(f"./push: {why}", file=sys.stderr)
        return 3

    steps = plan(
        branch,
        python=sys.executable,
        rebase=not ns.no_rebase,
        attest=not ns.no_attest,
        lanes=ns.lane,
        no_cache=ns.no_cache,
        pr=not ns.no_pr,
        base=ns.base,
        repo=repo,
    )
    for step in steps:
        if ns.dry_run:
            print(f"./push: would run {step.name}: {shlex.join(step.argv)}")
            continue
        if step.name == "pr":
            view_argv = ["gh", "pr", "view", branch, "--json", "url", "-q", ".url"]
            if repo:
                view_argv.extend(["-R", repo])
            code, url = _out(view_argv)
            if code == 0 and url:
                print(f"./push: PR {url}")
                continue
        code = run(step.argv)
        if code != 0:
            print(f"./push: {step.name} failed (exit {code}); nothing after it ran", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
