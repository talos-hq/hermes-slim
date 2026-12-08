"""The per-worker cgroup memory cap must not kill a Rust compile at 4 GiB.

A worker scope capped at 4 GiB OOM-kills ``rustc`` on a host with tens of GiB
free (observed: ``oom-kill:constraint=CONSTRAINT_MEMCG ... task=rustc ...
Killed process 2390297 (rustc) total-vm:5712816kB`` at a 4 GiB peak). Rust
commands therefore get their own, larger cap while every other worker keeps the
tight default, and neither can exceed the enclosing cgroup or half of RAM.
"""

import pytest

import gateway.systemd_scope as scope
import terminal_backends.process_registry as pr
import tools.process_registry_memory as pm

GIB = 1024 * 1024 * 1024


def _stub_host(monkeypatch, *, physical_gib: int, cgroup_max: str = "max") -> None:
    """Pin physical RAM and the enclosing cgroup so the bound is deterministic."""
    pages = physical_gib * GIB // 4096
    monkeypatch.setattr(
        pm.os,
        "sysconf",
        lambda name: {"SC_PHYS_PAGES": pages, "SC_PAGE_SIZE": 4096}[name],
    )
    monkeypatch.setattr(
        pm,
        "_cgroup_memory_max",
        lambda: int(cgroup_max) if cgroup_max.isdigit() else None,
    )


@pytest.mark.parametrize(
    "command",
    [
        "cargo build --release",
        "cargo test -p fbuild",
        "uv run cargo clippy --all-targets",
        "soldr cargo test",
        "rustc src/lib.rs",
        "cargo-nextest run",
        ["/bin/bash", "-lic", "set +m; cargo build"],
        ["uv", "run", "cargo", "test"],
    ],
)
def test_rust_toolchain_commands_are_recognized(command):
    assert pm.is_rust_build_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "true",
        "uv run python pipeline/zae.py scan",
        "ffmpeg -i a.mp4 -f null -",
        "git status",
        ["/bin/bash", "-lic", "set +m; echo hello"],
    ],
)
def test_non_rust_commands_keep_the_default(command):
    assert pm.is_rust_build_command(command) is False


def test_rust_command_gets_more_than_the_default_four_gib(monkeypatch):
    _stub_host(monkeypatch, physical_gib=128)
    monkeypatch.delenv("TERMINAL_LOCAL_MEMORY_MAX_MB", raising=False)

    assert pm.worker_memory_max_bytes("ffmpeg -i a.mp4 -f null -") == 4 * GIB
    # half of 128 GiB, not the 4 GiB default that was killing rustc
    assert pm.worker_memory_max_bytes("cargo build --release") == 64 * GIB


def test_rust_cap_still_cannot_widen_past_the_enclosing_cgroup(monkeypatch):
    _stub_host(monkeypatch, physical_gib=128, cgroup_max=str(1 * GIB))
    monkeypatch.delenv("TERMINAL_LOCAL_MEMORY_MAX_MB", raising=False)

    assert pm.worker_memory_max_bytes("cargo build") == 1 * GIB
    assert pm.worker_memory_max_bytes("true") == 1 * GIB


def test_rust_cap_never_exceeds_half_of_a_small_host(monkeypatch):
    _stub_host(monkeypatch, physical_gib=4)
    monkeypatch.delenv("TERMINAL_LOCAL_MEMORY_MAX_MB", raising=False)

    assert pm.worker_memory_max_bytes("cargo build") == 2 * GIB


def test_local_guard_override_still_tightens_a_rust_build(monkeypatch):
    _stub_host(monkeypatch, physical_gib=128)
    monkeypatch.setenv("TERMINAL_LOCAL_MEMORY_MAX_MB", "2048")

    assert pm.worker_memory_max_bytes("cargo build") == 2 * GIB


def test_scope_argv_carries_the_larger_cap_for_a_rust_build(monkeypatch):
    """End of the chain: the ``MemoryMax=`` handed to systemd-run, not just the helper."""
    _stub_host(monkeypatch, physical_gib=128)
    monkeypatch.delenv("TERMINAL_LOCAL_MEMORY_MAX_MB", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemd-run")

    rust = pr._build_systemd_scope_argv(
        ["/bin/bash", "-lic", "cargo build"], unit_suffix="t"
    )
    other = pr._build_systemd_scope_argv(["/bin/bash", "-lic", "true"], unit_suffix="t")

    assert f"MemoryMax={64 * GIB}" in rust
    assert f"MemoryMax={4 * GIB}" in other
    # the wrapped command itself is untouched
    assert rust[-3:] == ["/bin/bash", "-lic", "cargo build"]


def test_scope_probe_still_uses_the_small_default(monkeypatch):
    """The availability probe runs ``/bin/sh -c 'exit 0'``: never the Rust cap."""
    _stub_host(monkeypatch, physical_gib=128)
    monkeypatch.delenv("TERMINAL_LOCAL_MEMORY_MAX_MB", raising=False)

    probe = scope._systemd_scope_argv(
        "/usr/bin/systemd-run", "probe", "/bin/sh", "-c", "exit 0"
    )

    assert f"MemoryMax={4 * GIB}" in probe


def test_unreadable_cgroup_and_sysconf_still_yield_a_finite_rust_cap(monkeypatch):
    """No readable cgroup limit and no sysconf: fall back to a finite byte cap."""

    def boom(*_args, **_kwargs):
        raise OSError("no such source")

    monkeypatch.setattr(pm.Path, "read_text", boom)
    monkeypatch.setattr(pm.os, "sysconf", boom)
    monkeypatch.delenv("TERMINAL_LOCAL_MEMORY_MAX_MB", raising=False)

    assert (
        pm.worker_memory_max_bytes("cargo build") == pm.DEFAULT_WORKER_MEMORY_MAX_BYTES
    )


def test_rust_cap_is_finite():
    assert 4 * GIB < pm.RUST_BUILD_MEMORY_MAX_CAP_BYTES <= 64 * GIB
