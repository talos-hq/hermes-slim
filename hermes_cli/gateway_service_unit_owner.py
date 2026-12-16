"""Route ``gateway stop``/``restart`` through a systemd unit ``gateway install`` did not create.

``get_service_name()`` derives ``hermes-gateway-<hash>`` for a non-default HERMES_HOME and the
canonical checks only look for that file in the user unit dir, so a gateway supervised by a unit
with another name or path (a distro/NixOS-declared ``hermes-gateway.service`` in
``/etc/systemd/user``) looked unsupervised. ``restart --detach`` then stopped it and spawned a
detached replacement; the unit exited 75, ended ``failed``, and nothing supervised the gateway.
"""
from __future__ import annotations

import errno
import os
import subprocess
import sys
from pathlib import Path

SERVICE_NAME_ENV = "HERMES_GATEWAY_SERVICE_NAME"

_DONE = {"restart": "restarted", "stop": "stopped"}
_READONLY_ERRNOS = frozenset({errno.EROFS, errno.EACCES, errno.EPERM})


def _has_managed_canonical_unit(*, system: bool = False) -> bool:
    """True when a non-symlink canonical unit belonging to THIS home is installed."""
    from hermes_cli import gateway as gw
    scopes = (True,) if system else (False, True)
    return any(
        (p := gw.get_systemd_unit_path(system=s)).exists()
        and not p.is_symlink()
        and gw.gateway_service_owner.foreign_systemd_unit_home(s) is None
        for s in scopes
    )


def write_managed_unit(unit_path: Path, content: str) -> bool:
    """Write a gateway-managed systemd unit; return False for symlinked or read-only units."""
    if unit_path.is_symlink():
        return False
    try:
        unit_path.write_text(content, encoding="utf-8")
        return True
    except OSError as exc:
        if exc.errno in _READONLY_ERRNOS:
            return False
        raise


def _unit_name(name: str) -> str:
    return name if name.endswith(".service") else f"{name}.service"


def _is_unit_loaded(unit: str, scope: str) -> bool:
    """True when systemd knows *unit* in *scope* (``user`` or ``system``)."""
    from hermes_cli import gateway as gw
    try:
        result = gw._run_systemctl(
            ["show", unit, "--property=LoadState", "--value"],
            system=scope == "system", capture_output=True, text=True, timeout=10,
        )
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return False
    state = (getattr(result, "stdout", None) or "").strip()
    return getattr(result, "returncode", 1) == 0 and bool(state) and state != "not-found"


def _loaded_scope(unit: str, *, scopes: tuple[str, ...] = ("user", "system")) -> str | None:
    """``user``/``system`` when systemd knows *unit* in one of *scopes* (any unit path, generated too)."""
    for scope in scopes:
        if _is_unit_loaded(unit, scope):
            return scope
    return None


_ETC_USER_UNIT_DIR = Path("/etc/systemd/user")
_DEFAULT_UNIT_NAME = "hermes-gateway.service"


def _unit_belongs_to_current_home(unit: str, scope: str) -> bool:
    """False when *unit*'s backing file pins a ``HERMES_HOME`` other than the current home."""
    from hermes_cli import gateway as gw
    try:
        result = gw._run_systemctl(
            ["show", unit, "--property=FragmentPath", "--value"],
            system=scope == "system", capture_output=True, text=True, timeout=10,
        )
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return True
    frag = (getattr(result, "stdout", None) or "").strip()
    if getattr(result, "returncode", 1) != 0 or not frag or frag == "not-found":
        return True
    frag_path = Path(frag)
    if not frag_path.exists():
        return True
    pinned = gw._hermes_home_pinned_by_unit(frag_path)
    if not pinned:
        return True
    resolved_pinned = gw.gateway_service_owner._resolve(pinned)
    resolved_home = gw.gateway_service_owner._resolve(gw.get_hermes_home())
    return resolved_pinned is not None and resolved_pinned == resolved_home


def _packaged_user_unit_for_home() -> str | None:
    """Return ``hermes-gateway.service`` when ``/etc/systemd/user/hermes-gateway.service``
    is pinned to this home's ``HERMES_HOME`` (e.g. NixOS-declared user service, #250)."""
    from hermes_cli import gateway as gw
    unit_path = _ETC_USER_UNIT_DIR / _DEFAULT_UNIT_NAME
    if not unit_path.exists():
        return None
    pinned = gw._hermes_home_pinned_by_unit(unit_path)
    if not pinned:
        return None
    resolved_pinned = gw.gateway_service_owner._resolve(pinned)
    resolved_home = gw.gateway_service_owner._resolve(gw.get_hermes_home())
    if resolved_pinned is None or resolved_pinned != resolved_home:
        return None
    return _DEFAULT_UNIT_NAME if _is_unit_loaded(_DEFAULT_UNIT_NAME, "user") else None


def _select_owner(
    unit: str, scope: str | None, *, require_drivable: bool, scopes: tuple[str, ...]
) -> tuple[str, str] | None:
    if scope not in scopes:
        return None
    if require_drivable:
        return _drivable(unit, scope)
    return unit, scope


def _resolve_owner_unit(*, require_drivable: bool, system: bool = False) -> tuple[str, str] | None:
    from hermes_cli import gateway as gw
    scopes: tuple[str, ...] = ("system",) if system else ("user", "system")
    override = os.environ.get(SERVICE_NAME_ENV, "").strip()
    if override:
        unit = _unit_name(override)
        return _select_owner(unit, _loaded_scope(unit, scopes=scopes), require_drivable=require_drivable, scopes=scopes)
    if gw._systemd_unit_installed() and _has_managed_canonical_unit(system=system):
        return None  # the canonical install path owns it
    from gateway.status import get_running_pid
    from hermes_cli import main_dashboard as dash
    try:
        pid = get_running_pid()
    except OSError:  # an uninspectable gateway proves no owner; the caller's own path reports it
        pid = None
    owner = dash._systemd_owner_for_pid(pid) if pid and pid > 1 else None
    if owner is not None:
        selected = _select_owner(*owner, require_drivable=require_drivable, scopes=scopes)
        if selected is not None:
            return selected
    unit = _unit_name(gw.get_service_name())
    scope = _loaded_scope(unit, scopes=scopes)
    if scope is not None and _unit_belongs_to_current_home(unit, scope):
        loaded = _select_owner(unit, scope, require_drivable=require_drivable, scopes=scopes)
        if loaded is not None:
            return loaded
    if "user" in scopes:
        packaged = _packaged_user_unit_for_home()
        if packaged is not None:
            return _select_owner(packaged, "user", require_drivable=require_drivable, scopes=scopes)
    return None


def resolve_owner_unit() -> tuple[str, str] | None:
    """``(unit, scope)`` of the systemd unit that supervises this home's gateway outside the
    canonical install, else None.

    Order: the explicit ``HERMES_GATEWAY_SERVICE_NAME`` override; the unit whose live ``MainPID`` is
    the running gateway (its cgroup ends in ``<unit>.service``); the derived name when systemd loads
    it from a path the file check does not cover; or a packaged ``/etc/systemd/user/hermes-gateway.service``
    pinned to this ``HERMES_HOME``. An owner whose scope is unknown, or a system unit this non-root
    process cannot drive, is left to ``refuse_restart_of_service_managed_gateway``.
    """
    return _resolve_owner_unit(require_drivable=True)


def resolve_status_owner_unit(*, system: bool = False) -> tuple[str, str] | None:
    """Read-only counterpart to :func:`resolve_owner_unit` for ``hermes gateway status`` (#250).

    Unlike write verbs (``stop``/``restart``), ``systemctl status`` / ``show`` / ``is-active`` can
    inspect a system-scope unit without root, so any valid loaded scope matching *system* is returned.
    """
    return _resolve_owner_unit(require_drivable=False, system=system)


def owner_runtime_snapshot(gateway_pids: tuple[int, ...], *, system: bool = False):
    """Build a ``GatewayRuntimeSnapshot`` for an external/packaged systemd owner unit, or None."""
    from hermes_cli import gateway as gw
    owner = resolve_status_owner_unit(system=system)
    if owner is None:
        return None
    owner_unit, owner_scope = owner
    try:
        res = gw._run_systemctl(
            ["is-active", owner_unit], system=owner_scope == "system", timeout=10, **gw._CAPTURE_TEXT,
        )
        owner_running = res.stdout.strip() == "active"
    except (RuntimeError, subprocess.TimeoutExpired, OSError):
        owner_running = False
    return gw.GatewayRuntimeSnapshot(
        manager=f"systemd ({owner_scope})",
        service_installed=True,
        service_running=owner_running,
        gateway_pids=gateway_pids,
        service_scope=owner_scope,
        service_unit=owner_unit,
    )


def print_systemd_status_footer(
    unit_props: dict[str, str], *, system: bool, deep: bool, full: bool, svc: str,
    sudo: str, scope_flag: str, user_flag: str, start_cmd: str,
) -> None:
    """Render unit health diagnostics, linger status, and optional ``journalctl`` tail."""
    from hermes_cli import gateway as gw
    active_state = unit_props.get("ActiveState", "")
    result_code = unit_props.get("Result", "")
    if active_state == "activating" and unit_props.get("SubState", "") == "auto-restart":
        print("  ⏳ Restart pending: systemd is waiting to relaunch the gateway")
    elif gw._systemd_unit_is_start_limited(unit_props):
        print("  ⏳ Restart pending: systemd is temporarily rate-limiting starts")
        print(f"  Run after the start-limit window expires: {sudo}hermes gateway restart{scope_flag}")
        print(f"  Or clear it manually: systemctl {user_flag}reset-failed {svc}")
    elif active_state == "failed" and unit_props.get("ExecMainStatus", "") == str(gw.GATEWAY_SERVICE_RESTART_EXIT_CODE):
        print("  ⚠ Planned restart is stuck in systemd failed state (exit 75)")
        print(f"  Run: systemctl {user_flag}reset-failed {svc} && {start_cmd}")
    elif active_state == "failed" and result_code:
        print(f"  ⚠ Systemd unit result: {result_code}")

    if system:
        print("✓ System service starts at boot without requiring systemd linger")
    else:
        linger_enabled, linger_detail = gw.get_systemd_linger_status()
        if linger_enabled is True:
            print("✓ Systemd linger is enabled (service survives logout)")
        elif linger_enabled is False:
            print("⚠ Systemd linger is disabled (gateway may stop when you log out)")
            print("  Run: sudo loginctl enable-linger $USER")
        elif deep:
            print(f"⚠ Could not verify systemd linger ({linger_detail})")
            print("  If you want the gateway user service to survive logout, run:")
            print("  sudo loginctl enable-linger $USER")

    if deep:
        print()
        print("Recent logs:")
        log_cmd = ["journalctl"] + ([] if system else ["--user"]) + ["-u", svc, "-n", "20", "--no-pager"]
        if full:
            log_cmd.append("-l")
        subprocess.run(log_cmd, timeout=10, check=False)


def _drivable(unit: str, scope: str | None) -> tuple[str, str] | None:
    if scope == "user" or (scope == "system" and os.geteuid() == 0):  # windows-footgun: ok — systemd-only path
        return unit, scope
    return None


def route_to_owner_unit(verb: str) -> bool:
    """Run ``systemctl <verb>`` on the owning unit; True when it did. A failed unit verb exits
    non-zero: falling back to a detached spawn would orphan the service-owned gateway."""
    from hermes_cli import gateway as gw
    if not gw.supports_systemd_services():
        return False
    owner = resolve_owner_unit()
    if owner is None:
        return False
    unit, scope = owner
    if verb == "stop":
        gw._mark_planned_stop()
    try:
        result = gw._run_systemctl([verb, unit], system=scope == "system", timeout=90)
        ok = getattr(result, "returncode", 1) == 0
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        ok = False
    if ok:
        print(f"✓ Gateway {scope} service {unit} {_DONE[verb]}")
        return True
    gw.print_error(
        f"The gateway is supervised by systemd {scope} unit {unit}, and `systemctl"
        f"{' --user' if scope == 'user' else ''} {verb} {unit}` failed.\n"
        "Not starting a detached replacement: it would leave the gateway unsupervised."
    )
    sys.exit(1)
