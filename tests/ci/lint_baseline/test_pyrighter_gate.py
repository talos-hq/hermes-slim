"""Behaviour tests for the blocking pyrighter gate policy, env pinning, shim moves, and local entry point."""

from __future__ import annotations

import subprocess
import venv
from pathlib import Path

import pytest

from scripts.ci import lint_baseline
from tests.ci.lint_baseline.helpers import _git, _init_repo, _make_fake_tools


def test_fail_on_new_pyrighter_blocks_regressions_and_grandfathers_existing_renames_warnings_and_excluded(tmp_path):
    repo, _ = _init_repo(tmp_path)
    (repo / "pkg/mod.py").write_text(
        "DUP = 1  # PLANTED_PYRIGHTER\ndef ok() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    _git(repo, "commit", "-q", "-am", "seed preexisting in mod.py")
    base_sha = _git(repo, "rev-parse", "HEAD")

    ruff_bin, pyrighter_bin = _make_fake_tools(tmp_path)
    baseline_dir = tmp_path / "baseline"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "generate", "--out-dir", str(baseline_dir),
    ]) == 0

    gate_flags = [
        "--fail-on-new-pyrighter",
        "--pyrighter-ignore-rule", "reportMissingImports",
        "--pyrighter-exclude-prefix", "tests",
    ]

    # Pre-existing errors, line shifts, git mv renames, minor warnings, ignored rules, and tests/ stay green.
    _git(repo, "mv", "pkg/existing.py", "pkg/renamed.py")
    (repo / "pkg/mod.py").write_text(
        "# shifted line\nDUP = 1  # PLANTED_PYRIGHTER\n"
        "WARN = 1  # PLANTED_PYRIGHTER_WARN\n"
        "IMP = 1  # PLANTED_PYRIGHTER_IMPORT\n"
        "def ok() -> int:\n    return 2\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests/test_sample.py").write_text("TEST_ERR = 1  # PLANTED_PYRIGHTER\n", encoding="utf-8")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "clean refactor with rename, warning, ignored rule, and test error")

    out_green = tmp_path / "out-green"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "diff", "--base-sha", base_sha, "--baseline-dir", str(baseline_dir),
        "--out-dir", str(out_green), *gate_flags,
    ]) == 0

    # Same on cache miss (sparse fallback): rename + preexisting + advisory items stay green.
    out_green_miss = tmp_path / "out-green-miss"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "diff", "--base-sha", base_sha, "--baseline-dir", str(tmp_path / "no-cache"),
        "--out-dir", str(out_green_miss), *gate_flags,
    ]) == 0

    # Adding a second identical diagnostic in pkg/mod.py is caught (multiset subtraction, not set).
    (repo / "pkg/mod.py").write_text(
        "DUP = 1  # PLANTED_PYRIGHTER\nDUP = 1  # PLANTED_PYRIGHTER\ndef ok() -> int:\n    return 2\n",
        encoding="utf-8",
    )
    _git(repo, "commit", "-q", "-am", "duplicate preexisting error")
    out_dup = tmp_path / "out-dup"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "diff", "--base-sha", base_sha, "--baseline-dir", str(baseline_dir),
        "--out-dir", str(out_dup), *gate_flags,
    ]) == 1
    dup_summary = (out_dup / "summary.md").read_text(encoding="utf-8-sig")
    assert "Blocking pyrighter regressions (1)" in dup_summary
    assert "pkg/mod.py" in dup_summary


def test_fail_on_new_pyrighter_real_pyrighter_blocks_planted_and_cross_module_errors(tmp_path, real_pyrighter):
    repo, _ = _init_repo(tmp_path)
    (repo / "pkg/__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg/legacy.py").write_text("OLD_BAD: int = 'preexisting'\n", encoding="utf-8")
    (repo / "pkg/provider.py").write_text("def get() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "pkg/consumer.py").write_text(
        "from pkg.provider import get\n\nVALUE: int = get()\n", encoding="utf-8"
    )
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "base with legacy error and clean provider/consumer")
    base_sha = _git(repo, "rev-parse", "HEAD")

    ruff_bin, _ = _make_fake_tools(tmp_path)
    pyrighter_bin = real_pyrighter
    baseline_dir = tmp_path / "baseline"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "generate", "--out-dir", str(baseline_dir),
    ]) == 0

    # Clean edit passes while pkg/legacy.py keeps its pre-existing reportAssignmentType.
    (repo / "pkg/provider.py").write_text("def get() -> int:\n    return 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "clean edit")
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "diff", "--base-sha", base_sha, "--baseline-dir", str(baseline_dir),
        "--out-dir", str(tmp_path / "out-clean"), "--fail-on-new-pyrighter",
    ]) == 0

    # Bug 1 (obvious): direct reportAssignmentType fails on both cache hit and cache miss.
    (repo / "pkg/provider.py").write_text(
        "def get() -> int:\n    bad: int = 'oops'\n    return 2\n", encoding="utf-8"
    )
    _git(repo, "commit", "-q", "-am", "planted direct reportAssignmentType")
    for label, bdir in (("hit", baseline_dir), ("miss", tmp_path / "no-cache")):
        out_dir = tmp_path / f"out-direct-{label}"
        assert lint_baseline.main([
            "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
            "diff", "--base-sha", base_sha, "--baseline-dir", str(bdir),
            "--out-dir", str(out_dir), "--fail-on-new-pyrighter",
        ]) == 1, label
        assert "reportAssignmentType" in (out_dir / "summary.md").read_text(encoding="utf-8-sig")

    # Bug 2 (subtle cross-module): provider changes return type -> untouched consumer breaks
    # on BOTH cache hit and cache miss (full pyrighter diff catches untouched callers on miss too).
    (repo / "pkg/provider.py").write_text("def get() -> str:\n    return 'oops'\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "cross-module return type regression")
    for label, bdir in (("hit", baseline_dir), ("miss", tmp_path / "no-cache")):
        out_cross = tmp_path / f"out-cross-{label}"
        assert lint_baseline.main([
            "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
            "diff", "--base-sha", base_sha, "--baseline-dir", str(bdir),
            "--out-dir", str(out_cross), "--pyrighter-gate",
        ]) == 1, label
        cross_summary = (out_cross / "summary.md").read_text(encoding="utf-8-sig")
        assert "pkg/consumer.py" in cross_summary and "reportAssignmentType" in cross_summary

    # Local `pyrighter-gate` subcommand (used by scripts/check) enforces the same gate policy.
    assert lint_baseline.main([
        "--repo", str(repo), "--pyrighter-bin", pyrighter_bin, "pyrighter-gate", "--base", base_sha, "--head", "HEAD",
    ]) == 1


def test_pyrighter_gate_catches_pyi_only_changes_across_warm_cold_and_local(tmp_path, real_pyrighter):
    pyrighter_bin = real_pyrighter
    ruff_bin, _ = _make_fake_tools(tmp_path)

    # .pyi-only return-type change breaking an unchanged caller must fail consistently
    # across warm cache, cold cache miss, and local pyrighter-gate.
    repo, _ = _init_repo(tmp_path / "pyi")
    (repo / "pkg/__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg/stub.py").write_text("def get():\n    return 1\n", encoding="utf-8")
    (repo / "pkg/stub.pyi").write_text("def get() -> int: ...\n", encoding="utf-8")
    (repo / "pkg/caller.py").write_text("from pkg.stub import get\n\nVAL: int = get()\n", encoding="utf-8")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "typed stub + caller")
    base_sha = _git(repo, "rev-parse", "HEAD")

    baseline_dir = tmp_path / "pyi-baseline"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "generate", "--out-dir", str(baseline_dir),
    ]) == 0

    (repo / "pkg/stub.pyi").write_text("def get() -> str: ...\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "pyi-only breaking return type")

    for label, bdir in (("warm", baseline_dir), ("cold", tmp_path / "pyi-nocache")):
        out = tmp_path / f"out-pyi-{label}"
        assert lint_baseline.main([
            "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
            "diff", "--base-sha", base_sha, "--baseline-dir", str(bdir),
            "--out-dir", str(out), "--pyrighter-gate",
        ]) == 1, label
        assert "pkg/caller.py" in (out / "summary.md").read_text(encoding="utf-8-sig")
    assert lint_baseline.main([
        "--repo", str(repo), "--pyrighter-bin", pyrighter_bin, "pyrighter-gate", "--base", base_sha, "--head", "HEAD",
    ]) == 1


def test_advisory_diagnostics_never_grandfather_blocking_errors(tmp_path, real_pyrighter):
    pyrighter_bin = real_pyrighter
    ruff_bin, _ = _make_fake_tools(tmp_path)

    # 2a: Promoting an existing warning (minor) to an error (major) must block.
    repo, _ = _init_repo(tmp_path / "promote")
    pyproject = (repo / "pyproject.toml").read_text(encoding="utf-8-sig")
    warn, error = ("[tool.pyrighter]\nreportOptionalMemberAccess = " + f'"{level}"\n' for level in ("warning", "error"))
    assert "[tool.pyrighter]\n" in pyproject
    (repo / "pyproject.toml").write_text(pyproject.replace("[tool.pyrighter]\n", warn), encoding="utf-8")
    (repo / "pkg/call.py").write_text("import re\n\nRES = re.match('a', 'b').group()\n", encoding="utf-8")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "base with a warning")
    base_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "pyproject.toml").write_text(pyproject.replace("[tool.pyrighter]\n", error), encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "promote the warning to an error")
    out_promote = tmp_path / "out-promote"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "diff", "--base-sha", base_sha, "--baseline-dir", str(tmp_path / "no-cache"),
        "--out-dir", str(out_promote), "--pyrighter-gate",
    ]) == 1
    assert "reportOptionalMemberAccess" in (out_promote / "summary.md").read_text(encoding="utf-8-sig")

    # 2b: Moving a file with an error from tests/ into production must block (base classified
    # on its original tests/ path before applying rename mappings).
    repo2, _ = _init_repo(tmp_path / "tests-to-prod")
    (repo2 / "tests").mkdir(exist_ok=True)
    (repo2 / "tests/helper.py").write_text("BAD: int = 'from-tests'\n", encoding="utf-8")
    _git(repo2, "add", "--all")
    _git(repo2, "commit", "-q", "-m", "error in tests/")
    base2 = _git(repo2, "rev-parse", "HEAD")

    baseline2 = tmp_path / "tests-baseline"
    assert lint_baseline.main([
        "--repo", str(repo2), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "generate", "--out-dir", str(baseline2),
    ]) == 0

    _git(repo2, "mv", "tests/helper.py", "pkg/helper.py")
    _git(repo2, "commit", "-q", "-m", "move error from tests/ to production")
    for label, bdir in (("warm", baseline2), ("cold", tmp_path / "tests-nocache")):
        out = tmp_path / f"out-t2p-{label}"
        assert lint_baseline.main([
            "--repo", str(repo2), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
            "diff", "--base-sha", base2, "--baseline-dir", str(bdir),
            "--out-dir", str(out), "--pyrighter-gate",
        ]) == 1, label
        assert "pkg/helper.py" in (out / "summary.md").read_text(encoding="utf-8-sig")


def test_pyrighter_analysis_env_pinned_identically_across_base_head_and_entry_points(tmp_path, real_pyrighter, monkeypatch):
    pyrighter_bin = real_pyrighter
    ruff_bin, _ = _make_fake_tools(tmp_path)

    repo, _ = _init_repo(tmp_path / "envpin")
    (repo / "pkg/client.py").write_text(
        "import fake_openai\n\nfake_openai.client(api_key=123)\n", encoding="utf-8"
    )
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "base with preexisting bad third-party call")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # Install typed fake_openai ONLY in the head checkout's .venv (and ambient VIRTUAL_ENV/PYTHONPATH).
    venv_dir = repo / ".venv"
    venv.create(venv_dir, with_pip=False)
    site_packages = next(p for p in venv_dir.rglob("site-packages") if p.is_dir() and not p.is_symlink())
    (site_packages / "fake_openai.py").write_text(
        "def client(api_key: str) -> None:\n    pass\n", encoding="utf-8")
    monkeypatch.setenv("VIRTUAL_ENV", str(venv_dir))
    monkeypatch.setenv("PYTHONPATH", str(site_packages))

    # Comment-only edit must NOT fail even though only head has .venv (both sides use the same pinned env).
    (repo / "pkg/client.py").write_text(
        "# comment-only edit\nimport fake_openai\n\nfake_openai.client(api_key=123)\n",
        encoding="utf-8",
    )
    _git(repo, "commit", "-q", "-am", "comment-only edit")

    for cmd in (
        ["diff", "--base-sha", base_sha, "--baseline-dir", str(tmp_path / "no-cache"),
         "--out-dir", str(tmp_path / "out-default"), "--pyrighter-gate"],
        ["pyrighter-gate", "--base", base_sha, "--head", "HEAD"],
    ):
        assert lint_baseline.main(["--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin, *cmd]) == 0

    # Explicit --pyrighter-python pins BOTH base and head to venv_dir:
    # 1) Unchanged bad call still passes (pre-existing on both base and head).
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "--pyrighter-python", str(venv_dir),
        "pyrighter-gate", "--base", base_sha, "--head", "HEAD",
    ]) == 0

    # 2) Introducing a NEW bad argument type against fake_openai fails with --pyrighter-python.
    (repo / "pkg/client.py").write_text(
        "# comment-only edit\nimport fake_openai\n\n"
        "fake_openai.client(api_key=123)\n"
        "fake_openai.client(api_key=456)\n",
        encoding="utf-8",
    )
    _git(repo, "commit", "-q", "-am", "new bad third-party arg")
    out_typed = tmp_path / "out-typed"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "--pyrighter-python", str(venv_dir),
        "diff", "--base-sha", base_sha, "--baseline-dir", str(tmp_path / "no-cache"),
        "--out-dir", str(out_typed), "--pyrighter-gate",
    ]) == 1
    assert "pkg/client.py:5:" in (out_typed / "summary.md").read_text(encoding="utf-8-sig")


def test_forwarding_shim_move_preserves_pyrighter_baseline(tmp_path, real_pyrighter):
    pyrighter_bin = real_pyrighter
    ruff_bin, _ = _make_fake_tools(tmp_path)

    repo, _ = _init_repo(tmp_path / "shim")
    (repo / "hermes_agent/compat").mkdir(parents=True)
    (repo / "hermes_agent/compat/moves.py").write_text("MOVES: dict[str, str] = {}\n", encoding="utf-8")
    (repo / "pkg/old_mod.py").write_text(
        "OLD_BAD: int = 'preexisting'\ndef ok() -> int:\n    return 1\n", encoding="utf-8"
    )
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "base with old_mod error")
    base_sha = _git(repo, "rev-parse", "HEAD")

    baseline_dir = tmp_path / "shim-baseline"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "generate", "--out-dir", str(baseline_dir),
    ]) == 0

    # Move pkg/old_mod.py -> pkg/new_mod.py and leave a forwarding shim at pkg/old_mod.py
    # (git sees A pkg/new_mod.py + M pkg/old_mod.py, not R).
    (repo / "pkg/new_mod.py").write_text(
        "OLD_BAD: int = 'preexisting'\ndef ok() -> int:\n    return 1\n", encoding="utf-8"
    )
    (repo / "pkg/old_mod.py").write_text(
        "from pkg.new_mod import *  # noqa: F403\n", encoding="utf-8"
    )
    (repo / "hermes_agent/compat/moves.py").write_text(
        'MOVES: dict[str, str] = {"pkg.old_mod": "pkg.new_mod"}\n', encoding="utf-8"
    )
    (repo / ".gitattributes").write_text(
        "# BEGIN shims (generated by scripts/move/generate_shims.py; do not edit)\n"
        "/pkg/old_mod.py linguist-generated=true\n"
        "# END shims\n",
        encoding="utf-8",
    )
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "move old_mod to new_mod with forwarding shim")

    for label, bdir in (("warm", baseline_dir), ("cold", tmp_path / "shim-nocache")):
        out = tmp_path / f"out-shim-{label}"
        assert lint_baseline.main([
            "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
            "diff", "--base-sha", base_sha, "--baseline-dir", str(bdir),
            "--out-dir", str(out), "--pyrighter-gate",
        ]) == 0, label
    assert lint_baseline.main([
        "--repo", str(repo), "--pyrighter-bin", pyrighter_bin, "pyrighter-gate", "--base", base_sha, "--head", "HEAD",
    ]) == 0

    # Adding a brand-new error to the moved file still fails and points to the new line.
    (repo / "pkg/new_mod.py").write_text(
        "OLD_BAD: int = 'preexisting'\nNEW_BAD: int = 'regression'\ndef ok() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    _git(repo, "commit", "-q", "-am", "new error after shim move")
    out_reg = tmp_path / "out-shim-reg"
    assert lint_baseline.main([
        "--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin,
        "diff", "--base-sha", base_sha, "--baseline-dir", str(baseline_dir),
        "--out-dir", str(out_reg), "--pyrighter-gate",
    ]) == 1
    assert "pkg/new_mod.py:2:" in (out_reg / "summary.md").read_text(encoding="utf-8-sig")


def test_pyrighter_gate_missing_pyrighter_exits_2_without_traceback(tmp_path, monkeypatch, capsys):
    repo, base_sha = _init_repo(tmp_path / "missing-pyrighter")
    (repo / "pkg/mod.py").write_text("def ok() -> int:\n    return 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "change file")

    def _boom(_repo: Path) -> list[str]:
        raise RuntimeError("pyrighter gate needs pyrighter 1.1.0; found none.")

    monkeypatch.setattr(lint_baseline, "resolve_pyrighter", _boom)
    rc = lint_baseline.main(["--repo", str(repo), "pyrighter-gate", "--base", base_sha, "--head", "HEAD"])
    captured = capsys.readouterr()
    assert rc == 2
    assert "pyrighter gate failed: pyrighter gate needs pyrighter 1.1.0; found none." in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.parametrize(("cpus", "paired", "alone"), [(128, 8, 16), (4, 2, 4), (1, 1, 1)])
def test_pyrighter_runs_never_exceed_sixteen_cpus_together(tmp_path, monkeypatch, cpus, paired, alone):
    """Two uncapped type-checker runs took 88 CPUs and starved live call audio (#368)."""
    repo, base_sha = _init_repo(tmp_path)
    (repo / "pkg/mod.py").write_text("def ok() -> int:\n    return 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "edit")
    ruff_bin, pyrighter_bin = _make_fake_tools(tmp_path)

    caps: list[int] = []
    real_run = subprocess.run

    def recording_run(cmd, **kwargs):
        if "--threads" in cmd:
            caps.append(int(cmd[cmd.index("--threads") + 1]))
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(lint_baseline.subprocess, "run", recording_run)
    monkeypatch.setattr(lint_baseline.os, "cpu_count", lambda: cpus)

    tools = ["--repo", str(repo), "--ruff-bin", ruff_bin, "--pyrighter-bin", pyrighter_bin]
    diff = ["diff", "--base-sha", base_sha, "--baseline-dir", str(tmp_path / "no-cache")]
    lint_baseline.main([*tools, "pyrighter-gate", "--base", base_sha, "--head", "HEAD"])
    lint_baseline.main([*tools, *diff, "--out-dir", str(tmp_path / "out"), "--pyrighter-gate"])
    assert caps == [paired] * 4

    caps.clear()
    lint_baseline.main([*tools, "generate", "--out-dir", str(tmp_path / "baseline")])
    assert caps == [alone]


def test_base_without_pyrighter_settings_is_checked_under_the_pull_requests(tmp_path, real_pyrighter):
    """The PR that introduces [tool.pyrighter] must not be blamed for findings main already had."""
    repo, _ = _init_repo(tmp_path)
    configured = (repo / "pyproject.toml").read_text(encoding="utf-8-sig")
    head, _, tail = configured.partition("[tool.pyrighter]\n")
    (repo / "pyproject.toml").write_text(head, encoding="utf-8")
    # Strict inference, which only the settings turn on, changes the type named in the message.
    (repo / "pkg/old.py").write_text("ITEMS = [1, 'a']\nBAD: list[int] = ITEMS\n", encoding="utf-8")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "main before pyrighter")
    base_sha = _git(repo, "rev-parse", "HEAD")
    (repo / "pyproject.toml").write_text(head + "[tool.pyrighter]\n" + tail, encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "adopt pyrighter")
    gate = ["--repo", str(repo), "--pyrighter-bin", real_pyrighter, "pyrighter-gate", "--base", base_sha]
    assert lint_baseline.main([*gate, "--head", "HEAD"]) == 0

    (repo / "pkg/old.py").write_text("ITEMS = [1, 'a']\nBAD: list[int] = ITEMS\nNEW: int = 'x'\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "new error")
    assert lint_baseline.main([*gate, "--head", "HEAD"]) == 1
