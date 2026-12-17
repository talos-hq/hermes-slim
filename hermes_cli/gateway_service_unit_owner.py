"""Route ``gateway start``/``stop``/``restart`` and status through an external systemd unit.

``get_service_name()`` derives ``hermes-gateway-<hash>`` for a non-default HERMES_HOME and the
canonical checks only look for that file in the user unit dir, so a gateway supervised by a unit
with another name or path (a distro/NixOS-declared ``hermes-gateway.service`` in
``/etc/systemd/user``) looked unsupervised. ``restart --detach`` then stopped it and spawned a
detached replacement; the unit exited 75, ended ``failed``, and nothing supervised the gateway.
"""
from __future__ import annotations

import errno
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

SERVICE_NAME_ENV = "HERMES_GATEWAY_SERVICE_NAME"

_DONE = {"start": "started", "restart": "restarted", "stop": "stopped"}
_READONLY_ERRNOS = frozenset({errno.EROFS, errno.EACCES, errno.EPERM})
_ETC_USER_UNIT_DIR = Path("/etc/systemd/user")
_ETC_SYSTEM_UNIT_DIR = Path("/etc/systemd/system")
_DEFAULT_UNIT_NAME = "hermes-gateway.service"
_SYSTEMD_PERCENT_RE = re.compile(r"%(%|h)")


def _expand_systemd_env_value(value: str) -> str:
    home: str | None = None

    def _replace(match: re.Match[str]) -> str:
        nonlocal home
        if match.group(1) == "%":
            return "%"
        if home is None:
            home = str(Path.home())
        return home

    return _SYSTEMD_PERCENT_RE.sub(_replace, value)


def _tokenize_systemd_environment(body: str) -> list[str]:
    try:
        return shlex.split(body, comments=False, posix=True)
    except ValueError:
        if len(body) >= 2 and body[0] == body[-1] and body[0] in ('"', "'"):
            raw = body[1:-1]
            if body[0] == '"':
                raw = raw.replace('\\"', '"').replace("\\\\", "\\")
            return [raw]
        return [body]


def unit_environment_value(unit_path: Path, name: str) -> str | None:
    """Value of *name* from ``Environment=`` directives in *unit_path*.

    Handles multi-var lines (``Environment="FOO=1" "HERMES_HOME=/path"``), systemd
    ``\\"``/``\\\\``/``%%`` unescaping, and ``%h`` home expansion; None when absent.
    """
    try:
        text = unit_path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    prefix = f"{name}="
    found: str | None = None
    for line in text.splitlines():
        body = line.strip()
        if not body.startswith("Environment="):
            continue
        rhs = body[len("Environment="):].strip()
        if not rhs:
            found = None
            continue
        for token in _tokenize_systemd_environment(rhs):
            if token.startswith(prefix):
                found = _expand_systemd_env_value(token[len(prefix):]).strip() or None
    return found


def _has_managed_canonical_unit(*, scopes: tuple[str, ...] = ("user", "system")) -> bool:
    """True when a non-symlink canonical unit belonging to THIS home is installed."""
    from hermes_cli import gateway as gw
    return any(
        (p := gw.get_systemd_unit_path(system=(s == "system"))).exists()
        and not p.is_symlink()
        and gw.gateway_service_owner.foreign_systemd_unit_home(s == "system") is None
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
    state = (getattr(result, "stdout", None) or "").strip().removeprefix("LoadState=")
    return getattr(result, "returncode", 1) == 0 and bool(state) and state != "not-found"


def _is_unit_active(unit: str, scope: str) -> bool:
    from hermes_cli import gateway as gw
    try:
        result = gw._run_systemctl(
            ["is-active", unit], system=scope == "system", timeout=10, **gw._CAPTURE_TEXT,
        )
        return (getattr(result, "stdout", None) or "").strip() == "active"
    except (RuntimeError, subprocess.TimeoutExpired, OSError):
        return False


def _loaded_scope(unit: str, *, scopes: tuple[str, ...] = ("user", "system")) -> str | None:
    """``user``/``system`` when systemd knows *unit* in one of *scopes* (any unit path, generated too)."""
    for scope in scopes:
        if _is_unit_loaded(unit, scope):
            return scope
    return None


def _unit_fragment_path(unit: str, scope: str) -> Path | None:
    from hermes_cli import gateway as gw
    try:
        result = gw._run_systemctl(
            ["show", unit, "--property=FragmentPath", "--value"],
            system=scope == "system", capture_output=True, text=True, timeout=10,
        )
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return None
    frag = (getattr(result, "stdout", None) or "").strip().removeprefix("FragmentPath=")
    if getattr(result, "returncode", 1) != 0 or not frag or frag == "not-found":
        return None
    return Path(frag)


def _packaged_dirs_for_scope(scope: str) -> tuple[Path, ...]:
    if scope == "system":
        return (
            _ETC_SYSTEM_UNIT_DIR,
            Path("/usr/lib/systemd/system"),
            Path("/lib/systemd/system"),
            Path("/run/systemd/system"),
        )
    return (
        _ETC_USER_UNIT_DIR,
        Path("/usr/lib/systemd/user"),
        Path("/lib/systemd/user"),
        Path("/run/systemd/user"),
    )


def _unit_belongs_to_current_home(unit: str, scope: str) -> bool:
    """False when *unit*'s backing file pins a ``HERMES_HOME`` other than the current home."""
    from hermes_cli import gateway as gw
    frag_path = _unit_fragment_path(unit, scope)
    if frag_path is None or not frag_path.exists():
        return True
    pinned = gw._hermes_home_pinned_by_unit(frag_path)
    if not pinned:
        return True
    resolved_pinned = gw.gateway_service_owner._resolve(pinned)
    resolved_home = gw.gateway_service_owner._resolve(gw.get_hermes_home())
    return resolved_pinned is not None and resolved_pinned == resolved_home


def _packaged_unit_for_home(scope: str) -> str | None:
    """Return a packaged/external unit name in *scope* pinned to this home's ``HERMES_HOME`` (#250)."""
    from hermes_cli import gateway as gw
    resolved_home = gw.gateway_service_owner._resolve(gw.get_hermes_home())
    if resolved_home is None:
        return None
    candidates = tuple(dict.fromkeys((_unit_name(gw.get_service_name()), _DEFAULT_UNIT_NAME)))
    for unit_dir in _packaged_dirs_for_scope(scope):
        for name in candidates:
            unit_path = unit_dir / name
            if not unit_path.exists():
                continue
            pinned = gw._hermes_home_pinned_by_unit(unit_path)
            if pinned and gw.gateway_service_owner._resolve(pinned) == resolved_home:
                if _is_unit_loaded(name, scope):
                    return name
    return None


def _symlinked_canonical_unit_for_home(scope: str) -> str | None:
    from hermes_cli import gateway as gw
    is_system = scope == "system"
    unit_path = gw.get_systemd_unit_path(system=is_system)
    if not (unit_path.exists() and unit_path.is_symlink()):
        return None
    if gw.gateway_service_owner.foreign_systemd_unit_home(is_system) is not None:
        return None
    return unit_path.name if _is_unit_loaded(unit_path.name, scope) else None


def _is_packaged_unit_path(path: Path, scope: str) -> bool:
    if path.is_symlink():
        return True
    for packaged_dir in _packaged_dirs_for_scope(scope):
        if path == packaged_dir or packaged_dir in path.parents:
            return True
    try:
        st = path.stat()
    except OSError:
        return False
    return (st.st_mode & 0o222) == 0 or not os.access(path, os.W_OK)


def is_packaged_external_owner_unit(unit: str, scope: str) -> bool:
    """True when *unit* in *scope* is backed by a packaged or read-only unit file."""
    frag = _unit_fragment_path(unit, scope)
    if frag is not None:
        return _is_packaged_unit_path(frag, scope)
    for packaged_dir in _packaged_dirs_for_scope(scope):
        if (packaged_dir / unit).exists():
            return True
    from hermes_cli import gateway as gw
    canonical = gw.get_systemd_unit_path(system=scope == "system")
    if canonical.name == unit and canonical.exists():
        return _is_packaged_unit_path(canonical, scope)
    return False


def _select_owner(
    unit: str, scope: str | None, *, require_drivable: bool, scopes: tuple[str, ...]
) -> tuple[str, str] | None:
    if scope not in scopes:
        return None
    if require_drivable:
        return _drivable(unit, scope)
    return unit, scope


def _scopes_for(system: bool) -> tuple[str, ...]:
    return ("system",) if system else ("user", "system")


def _exact_scopes_for(system: bool | None) -> tuple[str, ...]:
    if system is None:
        return ("user", "system")
    return ("system",) if system else ("user",)


def _live_cgroup_owner() -> tuple[str, str | None] | None:
    from gateway.status import get_running_pid
    from hermes_cli import main_dashboard as dash
    try:
        pid = get_running_pid()
    except OSError:  # an uninspectable gateway proves no owner; the caller's own path reports it
        return None
    return dash._systemd_owner_for_pid(pid) if pid and pid > 1 else None


def _resolve_owner_unit(
    *, require_drivable: bool, scopes: tuple[str, ...], probe_unlisted: bool = True
) -> tuple[str, str] | None:
    from hermes_cli import gateway as gw
    override = os.environ.get(SERVICE_NAME_ENV, "").strip()
    if override:
        unit = _unit_name(override)
        return _select_owner(unit, _loaded_scope(unit, scopes=scopes), require_drivable=require_drivable, scopes=scopes)
    if gw._systemd_unit_installed() and _has_managed_canonical_unit(scopes=scopes):
        return None  # the canonical install path owns it
    owner = _live_cgroup_owner()
    if owner is not None:
        selected = _select_owner(*owner, require_drivable=require_drivable, scopes=scopes)
        if selected is not None:
            return selected
    for scope in scopes:
        unit_found = _packaged_unit_for_home(scope) or _symlinked_canonical_unit_for_home(scope)
        if unit_found is not None:
            selected = _select_owner(unit_found, scope, require_drivable=require_drivable, scopes=scopes)
            if selected is not None:
                return selected
    if probe_unlisted:
        unit = _unit_name(gw.get_service_name())
        scope = _loaded_scope(unit, scopes=scopes)
        if scope is not None and _unit_belongs_to_current_home(unit, scope):
            return _select_owner(unit, scope, require_drivable=require_drivable, scopes=scopes)
    return None


def resolve_owner_unit(*, system: bool = False) -> tuple[str, str] | None:
    """``(unit, scope)`` of the systemd unit that supervises this home's gateway outside the
    canonical install, else None.

    Order: the explicit ``HERMES_GATEWAY_SERVICE_NAME`` override; the unit whose live ``MainPID`` is
    the running gateway (its cgroup ends in ``<unit>.service``); a packaged/external unit pinned to
    this ``HERMES_HOME`` (e.g. ``/etc/systemd/user/hermes-gateway.service``); or the derived name
    when systemd loads it from a path the file check does not cover. An owner whose scope is
    unknown, or a system unit this non-root process cannot drive, is left to
    ``refuse_restart_of_service_managed_gateway``.
    """
    return _resolve_owner_unit(require_drivable=True, scopes=_scopes_for(system))


def resolve_status_owner_unit(*, system: bool = False) -> tuple[str, str] | None:
    """Read-only counterpart to :func:`resolve_owner_unit` for ``hermes gateway status`` (#250).

    Unlike write verbs (``start``/``stop``/``restart``), ``systemctl status`` / ``show`` /
    ``is-active`` can inspect a system-scope unit without root, so any valid loaded scope matching
    *system* is returned.
    """
    return _resolve_owner_unit(require_drivable=False, scopes=_scopes_for(system))


def external_owner_unit(*, system: bool | None = None) -> tuple[str, str] | None:
    """``(unit, scope)`` of an external/packaged systemd owner unit without blind ``systemctl``
    probes when no override, live PID, or on-disk packaged/symlinked unit is present."""
    from hermes_cli import gateway as gw
    if not gw.supports_systemd_services():
        return None
    return _resolve_owner_unit(
        require_drivable=False, scopes=_exact_scopes_for(system), probe_unlisted=False
    )


def external_owner_running_unit(*, system: bool | None = None) -> tuple[str, str] | None:
    """``(unit, scope)`` when an external/packaged systemd owner unit is currently active."""
    owner = external_owner_unit(system=system)
    if owner is None:
        return None
    return owner if _is_unit_active(*owner) else None


def refuse_duplicate_install_for_external_owner() -> bool:
    """True (after printing guidance) when an external systemd unit already owns this home."""
    from hermes_cli import gateway as gw
    owner = external_owner_unit()
    if owner is None:
        return False
    unit, scope = owner
    frag = _unit_fragment_path(unit, scope)
    where = f" ({frag})" if frag else ""
    gw.print_error(
        f"Refusing to install a duplicate systemd unit: this HERMES_HOME is already managed "
        f"by external systemd {scope} unit {unit}{where}.\n"
        f"  Use `hermes gateway start|stop|restart|status` to control {unit}, "
        f"or pass --force to install a separate unit anyway."
    )
    return True


def owner_runtime_snapshot(gateway_pids: tuple[int, ...], *, system: bool = False):
    """Build a ``GatewayRuntimeSnapshot`` for an external/packaged systemd owner unit, or None."""
    from hermes_cli import gateway as gw
    owner = resolve_status_owner_unit(system=system)
    if owner is None:
        return None
    owner_unit, owner_scope = owner
    return gw.GatewayRuntimeSnapshot(
        manager=f"systemd ({owner_scope})",
        service_installed=True,
        service_running=_is_unit_active(owner_unit, owner_scope),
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


def route_to_owner_unit(verb: str, *, system: bool = False) -> bool:
    """Run ``systemctl <verb>`` on the owning unit; True when it did. A failed unit verb exits
    non-zero: falling back to a detached spawn would orphan the service-owned gateway."""
    from hermes_cli import gateway as gw
    if not gw.supports_systemd_services():
        return False
    owner = resolve_owner_unit(system=system)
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
