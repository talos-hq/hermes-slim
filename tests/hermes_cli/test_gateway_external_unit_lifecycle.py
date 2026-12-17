"""External/NixOS systemd unit owner routing across gateway lifecycle verbs (#255).

Covers:
- ``gateway start`` and ``gateway start --all``
- ``gateway stop --all`` (stops owning unit before process sweep)
- ``gateway restart --all`` (restarts owning unit instead of SIGTERM + detached spawn)
- ``_guard_supervised_gateway_conflict`` (blocks foreground ``gateway run`` when active)
- ``systemd_install`` duplicate-unit guard (refuses unless ``force=True``)
- ``service_status()``, ``service_enabled()``, and ``ensure_gateway_service()``
- Multi-var / ``%h`` / systemd-escaped ``_unit_environment_value()`` parsing
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

GATEWAY_PID = 4242
UNIT = "hermes-gateway.service"
CGROUP = f"0::/user.slice/user-1000.slice/user@1000.service/app.slice/{UNIT}\n"

_FAKE_SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$FAKE_SYSTEMCTL_LOG"
scope="system"
case "$*" in *--user*) scope="user" ;; esac
loaded=""
if [ -n "$FAKE_UNIT_LOADED" ]; then
  if [ -z "$FAKE_UNIT_SCOPE" ] || [ "$FAKE_UNIT_SCOPE" = "$scope" ]; then
    loaded=1
  fi
fi
case "$*" in
  *"show {unit} --property=MainPID --value"*) [ -n "$loaded" ] && echo {pid} || echo 0 ;;
  *"show {unit} --property=LoadState --value"*) [ -n "$loaded" ] && echo loaded || echo not-found ;;
  *"show {unit} --property=FragmentPath --value"*) [ -n "$loaded" ] && echo "${{FAKE_FRAGMENT_PATH:-}}" || echo "" ;;
  *"is-active {unit}"*)
    echo "${{FAKE_ACTIVE_STATE:-active}}"
    [ "${{FAKE_ACTIVE_STATE:-active}}" = "active" ] && exit 0 || exit 3
    ;;
  *"is-enabled {unit}"*)
    state="${{FAKE_ENABLED_STATE:-enabled}}"
    echo "$state"
    [ "$state" = "enabled" ] || [ "$state" = "linked" ] && exit 0 || exit 1
    ;;
  *show*) echo not-found ;;
  *start*|*restart*|*stop*) exit "${{FAKE_VERB_RC:-0}}" ;;
esac
exit 0
"""


@pytest.fixture
def external_host(tmp_path, monkeypatch):
    from hermes_cli import gateway as gw
    from hermes_cli import gateway_service_unit_owner as owner_mod
    from hermes_cli import main_dashboard as dash

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "systemctl"
    fake.write_text(_FAKE_SYSTEMCTL.format(unit=UNIT, pid=GATEWAY_PID), encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    verbs = bin_dir / "fake-unit-manager"
    verbs.write_text(fake.read_text(encoding="utf-8"), encoding="utf-8")
    verbs.chmod(fake.stat().st_mode)
    log = tmp_path / "systemctl.log"
    log.touch()

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(gw, "_systemctl_cmd", lambda system=False: [str(verbs)] + ([] if system else ["--user"]))
    monkeypatch.setenv("FAKE_SYSTEMCTL_LOG", str(log))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("HERMES_GATEWAY_SERVICE_NAME", raising=False)

    etc_dir = tmp_path / "etc-systemd-user"
    etc_dir.mkdir()
    monkeypatch.setattr(owner_mod, "_ETC_USER_UNIT_DIR", etc_dir)
    monkeypatch.setattr(gw, "supports_systemd_services", lambda: True)
    monkeypatch.setattr(gw, "_refuse_from_inside_gateway", lambda *a, **k: None)
    monkeypatch.setattr(gw, "_dispatch_via_service_manager_if_s6", lambda *a, **k: False)
    monkeypatch.setattr(gw, "_dispatch_all_via_service_manager_if_s6", lambda *a, **k: False)
    monkeypatch.setattr(gw, "_service_mgmt_blocked", lambda: False)
    monkeypatch.setattr("hermes_constants.is_container", lambda: False)

    proc = tmp_path / "proc"
    proc.mkdir()

    def _cgroup_entries(pid):
        path = proc / str(pid) / "cgroup"
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                yield line.split("::", 1)[1]

    monkeypatch.setattr(dash, "_pid_unified_cgroup_entries", _cgroup_entries)

    def _install_packaged_unit(*, active: bool = False, enabled: str = "enabled", home: Path | None = None):
        target_home = home or gw.get_hermes_home()
        unit_file = etc_dir / UNIT
        unit_file.write_text(
            f'[Service]\nEnvironment="FOO=1" "HERMES_HOME={target_home}"\nExecStart=/bin/true\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("FAKE_UNIT_LOADED", "1")
        monkeypatch.setenv("FAKE_UNIT_SCOPE", "user")
        monkeypatch.setenv("FAKE_FRAGMENT_PATH", str(unit_file))
        monkeypatch.setenv("FAKE_ACTIVE_STATE", "active" if active else "inactive")
        monkeypatch.setenv("FAKE_ENABLED_STATE", enabled)
        if active:
            (proc / str(GATEWAY_PID)).mkdir(exist_ok=True)
            (proc / str(GATEWAY_PID) / "cgroup").write_text(CGROUP, encoding="utf-8")
            monkeypatch.setattr("gateway.status.get_running_pid", lambda *a, **k: GATEWAY_PID)
        else:
            monkeypatch.setattr("gateway.status.get_running_pid", lambda *a, **k: None)
        return unit_file

    return SimpleNamespace(
        gw=gw,
        owner_mod=owner_mod,
        log=log,
        etc_dir=etc_dir,
        tmp_path=tmp_path,
        install_packaged_unit=_install_packaged_unit,
    )


@pytest.mark.platforms("linux")
def test_cmd_start_routes_to_external_owner_unit_single_and_all(external_host, capsys, monkeypatch):
    gw = external_host.gw
    external_host.install_packaged_unit(active=False)
    monkeypatch.setattr(gw, "_guard_named_profile_under_multiplexer", lambda **k: None)
    monkeypatch.setattr(gw, "_service_call", lambda *a, **k: pytest.fail("must not fall back to canonical _service_call"))
    monkeypatch.setattr(gw, "_host_multiplexer_for_all_verb", lambda: None)
    monkeypatch.setattr("hermes_cli.gateway_profile_lifecycle.profile_lifecycle", lambda *a, **k: False)
    monkeypatch.setattr("hermes_cli.gateway_profile_lifecycle.clear_host_for_all_start", lambda *a, **k: True)
    import contextlib
    monkeypatch.setattr("hermes_cli.gateway_profile_lifecycle.host_scope_for_all_verb", lambda *a, **k: contextlib.nullcontext())

    gw._cmd_start(SimpleNamespace(system=False, all=False, force=False))
    out = capsys.readouterr().out
    assert f"Gateway user service {UNIT} started" in out
    assert f"--user start {UNIT}" in external_host.log.read_text(encoding="utf-8")

    external_host.log.write_text("", encoding="utf-8")
    gw._cmd_start(SimpleNamespace(system=False, all=True, force=False))
    out_all = capsys.readouterr().out
    assert f"Gateway user service {UNIT} started" in out_all
    assert f"--user start {UNIT}" in external_host.log.read_text(encoding="utf-8")


@pytest.mark.platforms("linux")
def test_cmd_start_external_owner_failure_exits_loudly_without_fallback(external_host, monkeypatch):
    gw = external_host.gw
    external_host.install_packaged_unit(active=False)
    monkeypatch.setenv("FAKE_VERB_RC", "1")
    monkeypatch.setattr(gw, "_guard_named_profile_under_multiplexer", lambda **k: None)
    monkeypatch.setattr(gw, "_service_call", lambda *a, **k: pytest.fail("must not fall back when owner start fails"))
    monkeypatch.setattr("hermes_cli.gateway_profile_lifecycle.profile_lifecycle", lambda *a, **k: False)

    with pytest.raises(SystemExit) as exc:
        gw._cmd_start(SimpleNamespace(system=False, all=False, force=False))
    assert exc.value.code == 1
    assert f"--user start {UNIT}" in external_host.log.read_text(encoding="utf-8")


@pytest.mark.platforms("linux")
def test_cmd_stop_all_stops_external_owner_unit_before_process_sweep(external_host, capsys, monkeypatch):
    import contextlib

    gw = external_host.gw
    external_host.install_packaged_unit(active=True)
    events: list[str] = []

    real_run = gw._run_systemctl

    def _recording_run(args, **kwargs):
        if args and args[0] == "stop":
            events.append(f"systemctl:{' '.join(args)}")
        return real_run(args, **kwargs)

    monkeypatch.setattr(gw, "_run_systemctl", _recording_run)
    monkeypatch.setattr(gw, "_host_multiplexer_for_all_verb", lambda: None)
    monkeypatch.setattr(gw, "kill_gateway_processes", lambda **k: events.append("kill_all") or 0)
    monkeypatch.setattr("hermes_cli.gateway_profile_lifecycle.profile_lifecycle", lambda *a, **k: False)
    monkeypatch.setattr("hermes_cli.gateway_profile_lifecycle.host_scope_for_all_verb", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.setattr("hermes_cli.gateway_lifecycle_guards.refuse_while_sessions_live", lambda *a, **k: None)

    gw._cmd_stop(SimpleNamespace(system=False, all=True, force=False))
    out = capsys.readouterr().out
    assert events == [f"systemctl:stop {UNIT}", "kill_all"]
    assert f"Gateway user service {UNIT} stopped" in out
    assert "Stopped 1 gateway process(es)" in out


@pytest.mark.platforms("linux")
def test_cmd_stop_all_external_owner_failure_exits_without_sigterm_resurrection(external_host, monkeypatch):
    import contextlib

    gw = external_host.gw
    external_host.install_packaged_unit(active=True)
    monkeypatch.setenv("FAKE_VERB_RC", "1")
    monkeypatch.setattr(gw, "_host_multiplexer_for_all_verb", lambda: None)
    monkeypatch.setattr(gw, "kill_gateway_processes", lambda **k: pytest.fail("must not SIGTERM after failed unit stop"))
    monkeypatch.setattr("hermes_cli.gateway_profile_lifecycle.profile_lifecycle", lambda *a, **k: False)
    monkeypatch.setattr("hermes_cli.gateway_profile_lifecycle.host_scope_for_all_verb", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.setattr("hermes_cli.gateway_lifecycle_guards.refuse_while_sessions_live", lambda *a, **k: None)

    with pytest.raises(SystemExit) as exc:
        gw._cmd_stop(SimpleNamespace(system=False, all=True, force=False))
    assert exc.value.code == 1


@pytest.mark.platforms("linux")
def test_restart_all_as_host_routes_to_external_owner_unit(external_host, capsys, monkeypatch):
    gw = external_host.gw
    external_host.install_packaged_unit(active=True)
    monkeypatch.setattr(gw, "kill_gateway_processes", lambda **k: pytest.fail("must not kill processes directly"))
    monkeypatch.setattr(gw, "_stop_host_multiplexer", lambda *a, **k: pytest.fail("must not SIGTERM host multiplexer"))
    monkeypatch.setattr(gw, "_spawn_detached_gateway", lambda *a, **k: pytest.fail("must not spawn unmanaged gateway"))
    monkeypatch.setattr(gw, "run_gateway", lambda *a, **k: pytest.fail("must not run foreground gateway"))

    gw._restart_all_as_host(owner=None, system=False, detach=True)
    out = capsys.readouterr().out
    assert f"Gateway user service {UNIT} restarted" in out
    assert f"--user restart {UNIT}" in external_host.log.read_text(encoding="utf-8")


@pytest.mark.platforms("linux")
def test_guard_supervised_gateway_conflict_blocks_when_external_owner_active(external_host, capsys, monkeypatch):
    gw = external_host.gw
    external_host.install_packaged_unit(active=True)
    monkeypatch.setattr(gw, "_running_under_gateway_supervisor", lambda: False)
    monkeypatch.setattr(gw, "find_gateway_pids", lambda *a, **k: [GATEWAY_PID])
    monkeypatch.setattr(gw, "_probe_systemd_service_running", lambda system=False: (False, False))

    with pytest.raises(SystemExit) as exc:
        gw._guard_supervised_gateway_conflict(force=False)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "already running under systemd (user)" in out

    # --force overrides the conflict guard.
    gw._guard_supervised_gateway_conflict(force=True)

    # Inactive external unit does not block a manual run.
    monkeypatch.setenv("FAKE_ACTIVE_STATE", "inactive")
    gw._guard_supervised_gateway_conflict(force=False)


@pytest.mark.platforms("linux")
def test_systemd_install_refuses_duplicate_unit_when_external_owner_exists(external_host, capsys, monkeypatch):
    gw = external_host.gw
    external_host.install_packaged_unit(active=False)
    canonical = gw.get_systemd_unit_path(system=False)
    assert not canonical.exists()

    with pytest.raises(SystemExit) as exc:
        gw.systemd_install(force=False, system=False, non_interactive=True)
    assert exc.value.code == 1
    assert not canonical.exists()
    out = capsys.readouterr().out
    assert UNIT in out

    # --force explicitly overrides the duplicate-unit guard.
    monkeypatch.setattr(gw, "has_legacy_hermes_units", lambda: False)
    monkeypatch.setattr(gw, "generate_systemd_unit", lambda **k: "[Service]\nExecStart=/bin/true\n")
    monkeypatch.setattr(gw.gateway_service_owner, "refuse_service_write", lambda *a, **k: False)
    monkeypatch.setattr(gw, "_prepare_service_launcher", lambda **k: None)
    monkeypatch.setattr(gw, "_ensure_linger_enabled", lambda: None)
    monkeypatch.setattr(gw, "print_systemd_scope_conflict_warning", lambda: None)
    monkeypatch.setattr(gw, "print_legacy_unit_warning", lambda: None)

    gw.systemd_install(force=True, system=False, non_interactive=True)
    assert canonical.exists()


@pytest.mark.platforms("linux")
def test_service_status_and_enabled_recognize_packaged_external_owner_unit(external_host, monkeypatch):
    from hermes_cli import gateway_setup_service as setup_service

    external_host.install_packaged_unit(active=False, enabled="enabled")
    monkeypatch.setattr("hermes_cli.config.is_managed", lambda: False)

    status = setup_service.service_status()
    assert status["installed"] is True
    assert status["enabled"] is True
    assert status["managed"] is True
    assert status["available"] is False
    assert status["reason"] == "managed"
    assert setup_service.service_enabled("systemd") is True

    monkeypatch.setenv("FAKE_ENABLED_STATE", "disabled")
    status_disabled = setup_service.service_status()
    assert status_disabled["installed"] is True
    assert status_disabled["enabled"] is False
    assert status_disabled["managed"] is True
    assert setup_service.service_enabled("systemd") is False


@pytest.mark.platforms("linux")
def test_service_status_custom_writable_external_unit_not_marked_managed(external_host, tmp_path, monkeypatch):
    from hermes_cli import gateway_setup_service as setup_service

    custom_dir = tmp_path / "custom-user-units"
    custom_dir.mkdir()
    custom_unit = custom_dir / UNIT
    custom_unit.write_text(
        f'[Service]\nEnvironment="HERMES_HOME={external_host.gw.get_hermes_home()}"\nExecStart=/bin/true\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_GATEWAY_SERVICE_NAME", UNIT)
    monkeypatch.setenv("FAKE_UNIT_LOADED", "1")
    monkeypatch.setenv("FAKE_UNIT_SCOPE", "user")
    monkeypatch.setenv("FAKE_FRAGMENT_PATH", str(custom_unit))
    monkeypatch.setenv("FAKE_ENABLED_STATE", "enabled")
    monkeypatch.setattr("gateway.status.get_running_pid", lambda *a, **k: None)
    monkeypatch.setattr("hermes_cli.config.is_managed", lambda: False)

    status = setup_service.service_status()
    assert status["installed"] is True
    assert status["enabled"] is True
    assert status["managed"] is False
    assert status["available"] is True
    assert status["reason"] is None


@pytest.mark.platforms("linux")
def test_ensure_gateway_service_uses_external_owner_without_installing_duplicate(external_host, monkeypatch):
    from hermes_cli import gateway_setup_service as setup_service

    gw = external_host.gw
    external_host.install_packaged_unit(active=False)
    monkeypatch.setattr(gw, "systemd_install", lambda **k: pytest.fail("must not install duplicate canonical unit"))
    monkeypatch.setattr(gw, "systemd_start", lambda **k: pytest.fail("must not call canonical systemd_start"))
    monkeypatch.setattr(gw, "_served_profile_needs_no_service", lambda: False)

    # Stopped external unit -> starts it via systemctl without installing canonical unit.
    assert setup_service.ensure_gateway_service(install=True) is True
    assert f"--user start {UNIT}" in external_host.log.read_text(encoding="utf-8")
    assert not gw.get_systemd_unit_path(system=False).exists()

    # Already active external unit -> returns True without calling start again.
    external_host.log.write_text("", encoding="utf-8")
    external_host.install_packaged_unit(active=True)
    assert setup_service.ensure_gateway_service(install=True) is True
    assert " start " not in external_host.log.read_text(encoding="utf-8")


def test_unit_environment_value_multi_var_quoting_and_percent_h(tmp_path, monkeypatch):
    from hermes_cli import gateway as gw

    fake_home = tmp_path / "alice"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    unit = tmp_path / "hermes-gateway.service"
    unit.write_text(
        "\n".join([
            "[Service]",
            'Environment="FOO=1" "HERMES_HOME=/var/lib/hermes" "BAR=hello world"',
            'Environment=PLAIN=alpha "SPACED=/dir with space/x" BETA=two',
            'Environment="HOME_EXPAND=%h/.hermes"',
            'Environment="LITERAL_PCT=%%h/not-home"',
            'Environment="HOSTILE=/opt/he\\"rmes/pl%%ug\\\\ins"',
            'Environment="OVERRIDE=first"',
            'Environment="OVERRIDE=second"',
        ]) + "\n",
        encoding="utf-8",
    )

    assert gw._unit_environment_value(unit, "FOO") == "1"
    assert gw._unit_environment_value(unit, "HERMES_HOME") == "/var/lib/hermes"
    assert gw._unit_environment_value(unit, "BAR") == "hello world"
    assert gw._unit_environment_value(unit, "PLAIN") == "alpha"
    assert gw._unit_environment_value(unit, "SPACED") == "/dir with space/x"
    assert gw._unit_environment_value(unit, "BETA") == "two"
    assert gw._unit_environment_value(unit, "HOME_EXPAND") == f"{fake_home}/.hermes"
    assert gw._unit_environment_value(unit, "LITERAL_PCT") == "%h/not-home"
    assert gw._unit_environment_value(unit, "HOSTILE") == '/opt/he"rmes/pl%ug\\ins'
    assert gw._unit_environment_value(unit, "OVERRIDE") == "second"
    assert gw._unit_environment_value(unit, "MISSING") is None
