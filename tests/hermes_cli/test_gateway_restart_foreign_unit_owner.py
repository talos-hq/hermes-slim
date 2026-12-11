"""``gateway restart --detach`` must restart a systemd unit ``gateway install`` did not create (#211).

A non-default HERMES_HOME derives ``hermes-gateway-<hash>``, so a gateway supervised by a declared
``hermes-gateway.service`` (``/etc/systemd/user``) looked unsupervised: the restart stopped it and
spawned a detached replacement, and the unit ended ``failed`` with nothing supervising the gateway.
"""
import os
import stat
from types import SimpleNamespace

import pytest

GATEWAY_PID = 4242
UNIT = "hermes-gateway.service"
CGROUP = f"0::/user.slice/user-1000.slice/user@1000.service/app.slice/{UNIT}\n"

_FAKE_SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$FAKE_SYSTEMCTL_LOG"
case "$*" in
  *"show {unit} --property=MainPID --value"*) [ -n "$FAKE_UNIT_LOADED" ] && echo {pid} || echo 0 ;;
  *"show {unit} --property=LoadState --value"*) [ -n "$FAKE_UNIT_LOADED" ] && echo loaded || echo not-found ;;
  *show*) echo not-found ;;
  *restart*|*stop*) exit "${{FAKE_VERB_RC:-0}}" ;;
esac
exit 0
"""


@pytest.fixture
def host(tmp_path, monkeypatch):
    from hermes_cli import gateway as gw
    from hermes_cli import gateway_runtime_start as start
    from hermes_cli import main_dashboard as dash

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "systemctl"
    fake.write_text(_FAKE_SYSTEMCTL.format(unit=UNIT, pid=GATEWAY_PID))
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    verbs = bin_dir / "fake-unit-manager"  # the verb seam's copy; a "systemctl" argv[0] trips the live guard
    verbs.write_text(fake.read_text())
    verbs.chmod(fake.stat().st_mode)
    log = tmp_path / "systemctl.log"
    log.touch()
    # Every systemctl call goes to the fake: the read-only MainPID probe via PATH, verbs via the seam.
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(gw, "_systemctl_cmd", lambda system=False: [str(verbs)] + ([] if system else ["--user"]))
    monkeypatch.setenv("FAKE_SYSTEMCTL_LOG", str(log))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # no canonical unit file
    monkeypatch.delenv("HERMES_GATEWAY_SERVICE_NAME", raising=False)

    proc = tmp_path / "proc"
    proc.mkdir()

    def _cgroup_entries(pid):  # a fake /proc/<pid>/cgroup
        path = proc / str(pid) / "cgroup"
        if path.is_file():
            for line in path.read_text().splitlines():
                yield line.split("::", 1)[1]

    monkeypatch.setattr(dash, "_pid_unified_cgroup_entries", _cgroup_entries)
    monkeypatch.setattr("gateway.status.get_running_pid", lambda *a, **k: GATEWAY_PID)
    monkeypatch.setattr(gw, "supports_systemd_services", lambda: True)
    monkeypatch.setattr(gw, "_refuse_from_inside_gateway", lambda *a, **k: None)
    monkeypatch.setattr(gw, "_dispatch_via_service_manager_if_s6", lambda *a, **k: False)
    monkeypatch.setattr(gw, "_reap_unsupervised_gateway_orphans", lambda *a, **k: 0)
    monkeypatch.setattr(gw, "stop_profile_gateway", lambda: True)
    monkeypatch.setattr(gw, "_wait_for_gateway_exit", lambda **k: None)
    monkeypatch.setattr(gw, "_wait_for_api_server_port_free", lambda *a, **k: None)
    monkeypatch.setattr("hermes_cli.gateway_supervised_restart.refuse_restart_of_service_managed_gateway",
                        lambda pid: None)
    spawned = []
    monkeypatch.setattr(start, "spawn_unmanaged_gateway", lambda home, **k: spawned.append(home))
    monkeypatch.setattr(gw, "run_gateway", lambda **k: spawned.append("foreground"))

    def _own_gateway():
        (proc / str(GATEWAY_PID)).mkdir()
        (proc / str(GATEWAY_PID) / "cgroup").write_text(CGROUP)
        monkeypatch.setenv("FAKE_UNIT_LOADED", "1")

    return SimpleNamespace(gw=gw, log=log, spawned=spawned, own_gateway=_own_gateway)


def _restart_detached(gw):
    gw._cmd_restart(SimpleNamespace(system=False, all=False, detach=True, force=False))


@pytest.mark.platforms("linux")
def test_detached_restart_routes_to_the_owning_unit_not_a_detached_spawn(host):
    host.own_gateway()
    assert host.gw.get_service_name() != UNIT.removesuffix(".service")  # the derived name misses it

    _restart_detached(host.gw)

    assert f"--user restart {UNIT}" in host.log.read_text()
    assert not host.spawned, "a service-owned gateway must never get a detached replacement"


@pytest.mark.platforms("linux")
def test_failed_unit_restart_fails_loudly_instead_of_spawning(host, monkeypatch):
    host.own_gateway()
    monkeypatch.setenv("FAKE_VERB_RC", "1")

    with pytest.raises(SystemExit) as exited:
        _restart_detached(host.gw)

    assert exited.value.code == 1
    assert not host.spawned


@pytest.mark.platforms("linux")
def test_detached_restart_without_any_service_still_spawns(host):
    with pytest.raises(SystemExit) as exited:
        _restart_detached(host.gw)

    assert exited.value.code == 0
    assert " restart " not in host.log.read_text()
    assert host.spawned == [host.gw.get_hermes_home()]


@pytest.mark.platforms("linux")
def test_symlinked_readonly_canonical_unit_routes_to_owner_and_never_rewrites(host, tmp_path, monkeypatch):
    """#244: a NixOS/home-manager symlink at ~/.config/systemd/user/hermes-gateway-<hash>.service
    pointing to a read-only unit must route restart through the live owning unit instead of
    crashing with EROFS in refresh_systemd_unit_if_needed."""
    host.own_gateway()
    target = tmp_path / "nix-store-unit.service"
    target.write_text(f"[Service]\nEnvironment=HERMES_HOME={host.gw.get_hermes_home()}\nExecStart=/bin/true\n")
    target.chmod(0o444)

    unit_path = host.gw.get_systemd_unit_path(system=False)
    unit_path.parent.mkdir(parents=True, exist_ok=True)
    unit_path.symlink_to(target)

    # Bypass the pytest-tmp write guard so refresh_systemd_unit_if_needed actually reaches the write path.
    monkeypatch.setattr(host.gw, "generate_systemd_unit",
                        lambda **k: "[Service]\nEnvironment=HERMES_HOME=/opt/hermes\nExecStart=/usr/bin/hermes\n")
    monkeypatch.setattr(host.gw.gateway_service_owner, "refuse_service_write", lambda *a, **k: False)
    monkeypatch.setattr(host.gw, "_prepare_service_launcher", lambda **k: None)

    # refresh_systemd_unit_if_needed must skip externally managed symlinked units cleanly (no PermissionError/EROFS)
    assert host.gw.refresh_systemd_unit_if_needed(system=False) is False

    # detached restart must route to the live cgroup owner unit rather than canonical systemd_restart
    monkeypatch.setattr(host.gw, "systemd_restart", lambda **k: (_ for _ in ()).throw(AssertionError("should not call canonical systemd_restart for symlinked alias")))
    _restart_detached(host.gw)
    assert f"--user restart {UNIT}" in host.log.read_text()
    assert not host.spawned


@pytest.mark.platforms("linux")
def test_readonly_regular_unit_file_skips_rewrite_without_crashing(host, monkeypatch):
    """#244: a non-symlink read-only (0o444) systemd unit file returns False from
    refresh_systemd_unit_if_needed instead of raising PermissionError/EROFS."""
    unit_path = host.gw.get_systemd_unit_path(system=False)
    unit_path.parent.mkdir(parents=True, exist_ok=True)
    unit_path.write_text(f"[Service]\nEnvironment=HERMES_HOME={host.gw.get_hermes_home()}\nExecStart=/bin/true\n")
    unit_path.chmod(0o444)
    try:
        monkeypatch.setattr(host.gw, "generate_systemd_unit",
                            lambda **k: "[Service]\nEnvironment=HERMES_HOME=/opt/hermes\nExecStart=/usr/bin/hermes\n")
        monkeypatch.setattr(host.gw.gateway_service_owner, "refuse_service_write", lambda *a, **k: False)
        monkeypatch.setattr(host.gw, "_prepare_service_launcher", lambda **k: None)

        assert host.gw.refresh_systemd_unit_if_needed(system=False) is False
    finally:
        unit_path.chmod(0o644)
