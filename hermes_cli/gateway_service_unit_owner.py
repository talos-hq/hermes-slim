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


def _has_managed_canonical_unit() -> bool:
    """True when a non-symlink canonical unit belonging to THIS home is installed."""
    from hermes_cli import gateway as gw
    return any(
        (p := gw.get_systemd_unit_path(system=s)).exists()
        and not p.is_symlink()
        and gw.gateway_service_owner.foreign_systemd_unit_home(s) is None
        for s in (False, True)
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


def _loaded_scope(unit: str) -> str | None:
    """``user``/``system`` when systemd knows *unit* there (any unit path, generated units too)."""
    from hermes_cli import gateway as gw
    for scope in ("user", "system"):
        try:
            result = gw._run_systemctl(["show", unit, "--property=LoadState", "--value"],
                                       system=scope == "system", capture_output=True, text=True, timeout=10)
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            continue
        state = (getattr(result, "stdout", None) or "").strip()
        if getattr(result, "returncode", 1) == 0 and state and state != "not-found":
            return scope
    return None


def resolve_owner_unit() -> tuple[str, str] | None:
    """``(unit, scope)`` of the systemd unit that supervises this home's gateway outside the
    canonical install, else None.

    Order: the explicit ``HERMES_GATEWAY_SERVICE_NAME`` override; the unit whose live ``MainPID`` is
    the running gateway (its cgroup ends in ``<unit>.service``); the derived name when systemd loads
    it from a path the file check does not cover. An owner whose scope is unknown, or a system unit
    this non-root process cannot drive, is left to ``refuse_restart_of_service_managed_gateway``.
    """
    from hermes_cli import gateway as gw
    override = os.environ.get(SERVICE_NAME_ENV, "").strip()
    if override:
        unit = _unit_name(override)
        return _drivable(unit, _loaded_scope(unit))
    if gw._systemd_unit_installed() and _has_managed_canonical_unit():
        return None  # the canonical install path owns it
    from gateway.status import get_running_pid
    from hermes_cli import main_dashboard as dash
    try:
        pid = get_running_pid()
    except OSError:  # an uninspectable gateway proves no owner; the caller's own path reports it
        pid = None
    owner = dash._systemd_owner_for_pid(pid) if pid and pid > 1 else None
    if owner is not None:
        return _drivable(*owner)
    unit = _unit_name(gw.get_service_name())
    return _drivable(unit, _loaded_scope(unit))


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
