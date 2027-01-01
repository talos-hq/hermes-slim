"""Non-installing service-manager operations for an explicit canonical profile.

The legacy start helpers refresh units, regenerate plists, or fall back to
unmanaged processes. Client startup must not call those helpers.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import plistlib
import shlex
import subprocess
import sys
import time
from xml.parsers.expat import ExpatError

from gateway.runtime_contract import RuntimeState
from hermes_cli._subprocess_compat import windows_hide_flags
from hermes_platform.resolver import system_tool


class RuntimeStartError(RuntimeError):
    state: RuntimeState  # annotation only, set in __init__
    def __init__(self, reason: str, state: RuntimeState = "inaccessible", *, detail: str | None = None):
        # ``reason`` is the stable code callers match on; ``detail`` is what the user reads.
        super().__init__(reason)
        self.reason, self.state = reason, state
        # One line, bounded: Desktop prints the first line of ``detail`` after the reason code. It echoes
        # service definitions and child output that users paste into reports, so redact before truncating.
        if detail:
            from agent.redact import redact_sensitive_text
            detail = " ".join(redact_sensitive_text(detail, force=True, redact_url_credentials=True).split())[:500]
        self.detail = detail or None


def remaining(deadline: float) -> float:
    budget = deadline - time.monotonic()
    if budget <= 0:
        raise TimeoutError
    return budget


def service_suffix(home: Path) -> str:
    """Host-service suffix for the REQUESTED home, never the initiating client's env.

    Same rule as ``hermes_cli.gateway._profile_suffix``: only the platform-native
    default home owns the bare unit name; ``<root>/profiles/<name>`` yields the
    profile name; any other root (Docker, a temp harness) yields a path hash so a
    custom root can never resolve to the production ``hermes-gateway`` unit.
    """
    from hermes_constants import account_default_hermes_home
    from hermes_cli.gateway import _profile_name_from_home
    default = account_default_hermes_home().resolve()
    home = home.resolve()
    if home == default:
        return ""
    root = default
    if not home.is_relative_to(default):
        root = home.parent.parent if home.parent.name == "profiles" else home
    if home != root:
        name = _profile_name_from_home(home, root)
        if name:
            return name
    return hashlib.sha256(str(home).encode()).hexdigest()[:8]


@dataclass(frozen=True)
class ExistingService:
    backend: str
    start_argv: tuple[str, ...]
    running: bool = False


def _run(argv: list[str] | tuple[str, ...], deadline: float, *, encoding: str | None = "utf-8",
         executable: str | None = None):
    # *executable*: the program to start, so argv[0] (and the failure detail) keeps the name users know.
    return subprocess.run(argv, executable=executable, stdin=subprocess.DEVNULL, capture_output=True,
                          text=encoding is not None, encoding=encoding, errors="strict" if encoding else None,
                          creationflags=windows_hide_flags(), timeout=remaining(deadline), check=False)


def _verify_binding(verify, *args, **kwargs):
    try:
        return verify(*args, **kwargs)
    except (ValueError, TypeError, KeyError, AttributeError, ExpatError) as exc:
        reason = str(exc)
        if reason in {"profile_mismatch", "service_account_mismatch", "service_disabled"}:
            raise RuntimeStartError(reason) from None
        raise RuntimeStartError("service_identity_unverified", detail=_unverified_detail(exc)) from None


def _unverified_detail(exc: Exception) -> str:
    return getattr(exc, "check", None) or f"{type(exc).__name__} while reading the service definition: {exc}"


def _child_failure(argv: list[str] | tuple[str, ...], code: int, output: str) -> str:
    first = next((line.strip() for line in (output or "").splitlines() if line.strip()), "no output")
    return f"{' '.join(argv)} exited {code}: {first}"


def _exists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


_SERVICE_NAME_ENV = "HERMES_GATEWAY_SERVICE_NAME"
_PACKAGED_USER_UNIT = "hermes-gateway.service"
_SYSTEMD_USER_DIRS = (
    Path("/etc/systemd/user"),
    Path("/usr/lib/systemd/user"),
    Path("/lib/systemd/user"),
)
_SYSTEMD_SYSTEM_DIRS = (
    Path("/etc/systemd/system"),
    Path("/usr/lib/systemd/system"),
    Path("/lib/systemd/system"),
)


def _parse_systemctl_show(stdout: str) -> dict[str, str]:
    """Parse ``systemctl show`` lines, preserving repeated keys (e.g. multiple EnvironmentFiles=)."""
    props: dict[str, str] = {}
    for line in stdout.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key in props:
            if value:
                props[key] = f"{props[key]}\n{value}" if props[key] else value
        else:
            props[key] = value
    return props


def _unit_file_hermes_home(path: Path) -> str | None:
    """Return the last ``Environment=`` ``HERMES_HOME`` value in *path*, or None."""
    from hermes_cli.gateway_runtime_service_identity import read_definition
    from hermes_cli.gateway_service_unit_owner import _expand_systemd_env_value

    try:
        text = read_definition(path).decode("utf-8-sig")
    except (OSError, ValueError):
        return None
    found: str | None = None
    for line in text.splitlines():
        body = line.strip()
        if not body.startswith("Environment="):
            continue
        raw = body[len("Environment="):].strip()
        if not raw:
            found = None
            continue
        try:
            tokens = shlex.split(raw)
        except ValueError:
            continue
        for token in tokens:
            key, sep, val = token.partition("=")
            if sep and key == "HERMES_HOME":
                found = _expand_systemd_env_value(val).strip() or None
    return found


def _packaged_unit_matches_home(unit_name: str, home: Path, user_dirs: tuple[Path, ...]) -> bool:
    """True when a packaged user unit (plus drop-ins) pins *home* (or uses a specifier to resolve via systemd)."""
    unit_file = next((d / unit_name for d in user_dirs if _exists(d / unit_name)), None)
    if unit_file is None:
        return False
    pinned = _unit_file_hermes_home(unit_file)
    dropins: dict[str, Path] = {}
    for directory in user_dirs:
        dropin_dir = directory / f"{unit_name}.d"
        try:
            entries = sorted(dropin_dir.iterdir()) if dropin_dir.is_dir() else ()
        except OSError:
            entries = ()
        for entry in entries:
            if entry.suffix == ".conf" and entry.name not in dropins:
                dropins[entry.name] = entry
    for name in sorted(dropins):
        override = _unit_file_hermes_home(dropins[name])
        if override is not None:
            pinned = override
    if not pinned:
        return False
    if "%" in pinned:
        return True
    if not Path(pinned).is_absolute():
        return False
    return os.path.normcase(str(Path(pinned).resolve())) == os.path.normcase(str(home.resolve()))


def _systemd_candidate_units(
    home: Path, user_dirs: tuple[Path, ...], system_dirs: tuple[Path, ...],
) -> list[str]:
    """Installed systemd unit names that may serve *home*, deduplicated in discovery order."""
    candidates: list[str] = []
    all_dirs = (*user_dirs, *system_dirs)

    override = os.environ.get(_SERVICE_NAME_ENV, "").strip()
    if override:
        override_unit = override if override.endswith(".service") else f"{override}.service"
        candidates.append(override_unit)

    suffix = service_suffix(home)
    derived = f"hermes-gateway{'-' + suffix if suffix else ''}.service"
    if derived not in candidates and any(_exists(d / derived) for d in all_dirs):
        candidates.append(derived)

    if (
        _PACKAGED_USER_UNIT not in candidates
        and any(_exists(d / _PACKAGED_USER_UNIT) for d in _SYSTEMD_USER_DIRS)
        and _packaged_unit_matches_home(_PACKAGED_USER_UNIT, home, user_dirs)
    ):
        candidates.append(_PACKAGED_USER_UNIT)

    return candidates


def _probe_systemd_scope(
    unit: str, *, system: bool, installed_in_scope: bool, home: Path, deadline: float,
) -> ExistingService | None:
    from hermes_cli import gateway as gw
    from hermes_cli.gateway_runtime_service_identity import ForeignRoot, SYSTEMD_IDENTITY_PROPERTIES, verify_systemd

    command = gw._systemctl_cmd(system)
    result = _run([*command, "show", unit, "--no-pager", "--all",
                   "--property=LoadState,ActiveState,SubState,UnitFileState," + ",".join(SYSTEMD_IDENTITY_PROPERTIES)], deadline)
    props = _parse_systemctl_show(result.stdout)
    if not installed_in_scope and (result.returncode or props.get("LoadState") == "not-found"):
        # Nothing installed in this scope: an unreachable or empty manager there has no
        # unit that could serve or block this home.
        return None
    if result.returncode or props.get("LoadState") != "loaded":
        raise RuntimeStartError("service_manager_unavailable")
    if props.get("UnitFileState") in {"masked", "masked-runtime"}:
        raise RuntimeStartError("service_masked")
    state = props.get("ActiveState")
    if state == "deactivating":
        raise RuntimeStartError("service_draining", "draining")
    if state not in {"inactive", "active", "activating", "reloading", "failed"}:
        raise RuntimeStartError("service_state_unknown")
    if state == "failed":
        raise RuntimeStartError("service_failed")
    environment = _run([*command, "show-environment"], deadline)
    if environment.returncode:
        raise RuntimeStartError("service_identity_unverified", detail=_child_failure(
            [*command, "show-environment"], environment.returncode, environment.stderr or environment.stdout))
    try:
        verify_systemd(props, environment.stdout, home, system=system)
    except ForeignRoot:
        # A unit named like ours but pinned to another HOME root belongs to a
        # different install (a sandbox HOME beside a real one); it neither serves
        # nor blocks this home.
        return None
    except ValueError as exc:
        reason = str(exc)
        if reason in {"profile_mismatch", "service_account_mismatch"}:
            raise RuntimeStartError(reason) from None
        raise RuntimeStartError("service_identity_unverified", detail=_unverified_detail(exc)) from None
    return ExistingService("systemd", tuple([*command, "--no-ask-password", "start", unit]),
                           state != "inactive")


def _systemd(home: Path, deadline: float) -> ExistingService | None:
    from hermes_cli.service_manager import _s6_running
    if _s6_running():
        raise RuntimeStartError("external_supervisor")
    user_dirs = (Path.home() / ".config/systemd/user", *_SYSTEMD_USER_DIRS)
    system_dirs = _SYSTEMD_SYSTEM_DIRS
    # On non-systemd hosts there is no manager to own transient units. Installed
    # definitions still count: a broken manager is not permission to bypass one.
    # Every Hermes entrypoint ensures the gateway, so a host with no installed unit must not
    # touch the service manager at all (a headless runner has no user bus to answer it).
    # With a unit installed anywhere, both scopes are asked: two claiming the home is a conflict.
    candidates = _systemd_candidate_units(home, user_dirs, system_dirs)
    if not candidates:
        return None
    found = []
    for unit in candidates:
        scope_installed = (
            any(_exists(d / unit) for d in user_dirs),
            any(_exists(d / unit) for d in system_dirs),
        )
        for system in (False, True):
            service = _probe_systemd_scope(
                unit, system=system, installed_in_scope=scope_installed[int(system)],
                home=home, deadline=deadline,
            )
            if service is not None:
                found.append(service)
    if len(found) > 1:
        raise RuntimeStartError("service_scope_conflict", "conflict")
    return found[0] if found else None


def _s6(home: Path, deadline: float) -> ExistingService | None:
    """Find the container gateway slot that owns ``home``.

    TUI clients call ``ensure_gateway_runtime`` inside the Docker image too.
    They must request that s6 starts the registered slot, rather than falling
    through the Linux systemd probe and treating s6 as inaccessible.
    """
    from hermes_cli.service_manager import S6ServiceManager
    from hermes_cli.gateway_runtime_multiplex import implied_host_root

    # with-contenv is also the service run script's authority. The initiating
    # client may have selected a named profile or a different install root.
    try:
        container_home = Path("/run/s6/container_environment/HERMES_HOME").read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError) as exc:
        raise RuntimeStartError("service_identity_unverified",
                                detail=f"cannot read the container's HERMES_HOME: {exc}") from None
    if not container_home:
        raise RuntimeStartError("service_identity_unverified", detail="the container's HERMES_HOME is empty")
    root = Path(container_home).resolve()
    home = home.resolve()
    if home != root and home.parent != root / "profiles":
        raise RuntimeStartError("profile_mismatch")
    # A normal named profile belongs to the root multiplexer. Returning None
    # lets ensure select its host, including a first boot with no saved verdict.
    if home != root and implied_host_root(home) == root:
        return None
    profile = "default" if home == root else home.name
    manager = S6ServiceManager()
    service_name = f"gateway-{profile}"
    if not (manager.scandir / service_name).is_dir():
        raise RuntimeStartError("service_manager_unavailable")
    return ExistingService("s6", (service_name,), manager.is_running(service_name))


def _launchd(home: Path, deadline: float) -> ExistingService | None:
    import pwd
    suffix = service_suffix(home)
    label = f"ai.hermes.gateway{'-' + suffix if suffix else ''}"
    account = pwd.getpwuid(os.getuid())  # windows-footgun: ok — native launchd only
    account_home = Path(account.pw_dir)
    plist = account_home / "Library/LaunchAgents" / f"{label}.plist"
    from hermes_cli.gateway_runtime_service_identity import verify_launchd_loaded, verify_launchd_plist, read_definition
    installed = _exists(plist)
    domains = [f"gui/{os.getuid()}", f"user/{os.getuid()}"]  # windows-footgun: ok — native launchd only
    found = []
    loaded = []
    for domain in domains:
        result = _run(["launchctl", "print", f"{domain}/{label}"], deadline)
        if result.returncode == 0:
            loaded.append(result.stdout)
            found.append(ExistingService("launchd", ("launchctl", "kickstart", f"{domain}/{label}"),
                                         "state = running" in result.stdout))
            continue
        # launchctl's native absent-service code; other errors retain uncertainty.
        if result.returncode != 113:
            raise RuntimeStartError("service_manager_unavailable")
    if len(found) > 1:
        raise RuntimeStartError("service_scope_conflict", "conflict")
    if found:
        _verify_binding(verify_launchd_loaded, loaded[0], home, uid=os.getuid(), username=account.pw_name)  # windows-footgun: ok — native launchd only
        return found[0]
    if installed:
        definition = _verify_binding(plistlib.loads, read_definition(plist))
        _verify_binding(verify_launchd_plist, definition, label, home)
        # Load ONLY the existing file, never bootout/rewrite or kickstart -k.
        return ExistingService("launchd", ("launchctl", "bootstrap", domains[0], str(plist)))
    return None


def _windows_task_name(home: Path) -> str:
    suffix = service_suffix(home)
    return f"Hermes_Gateway{'_' + suffix if suffix else ''}"


def refresh_ready_owner_launcher(home: Path, observed) -> None:
    """Repair a ready owner's logon launcher (``refresh_dead_launcher``). Ensure returns a ready owner
    before discovery, yet one can run on the new payload while its launcher still names the deleted
    interpreter: started by ``hermes gateway start``, or the old payload removed once it outlived it."""
    if observed.state != "ready" or sys.platform != "win32":
        return
    from hermes_cli.gateway_runtime import control_home_for
    from hermes_cli.gateway_windows_store import refresh_dead_launcher
    owner = control_home_for(home, observed.endpoint)
    refresh_dead_launcher(owner, _windows_task_name(owner))


def _windows(home: Path, deadline: float) -> ExistingService | None:
    from hermes_cli.gateway_windows import _decode_schtasks_output
    from hermes_cli.gateway_windows_store import launcher_blocked, refresh_dead_launcher
    name = _windows_task_name(home)
    # Before the task runs it, and for the next logon: a Store update deletes the launcher's interpreter.
    refresh_dead_launcher(home, name)

    def query(refusal: str, *argv: str, executable: str | None = None) -> str:
        # schtasks/whoami write the console code page, and /XML declares UTF-16 over those bytes:
        # decode like the drift check does (#116193) instead of the locale codec or raw bytes (#139083).
        result = _run(list(argv), deadline, encoding=None, executable=executable)
        if result.returncode:
            output = _decode_schtasks_output(result.stderr or result.stdout or b"")
            raise RuntimeStartError(refusal, detail=_child_failure(argv, result.returncode, output))
        return _decode_schtasks_output(result.stdout or b"")

    rows = csv.reader(io.StringIO(query("service_manager_unavailable", "schtasks.exe", "/Query", "/FO", "CSV", "/NH")))
    # Orphaned TaskCache entries print localized one-field diagnostics among the rows (#142140). Only a
    # well-formed row can name our task, so skipping the rest can only fall through to the unmanaged path.
    if any(len(row) == 3 and row[0].lstrip("\\") == name for row in rows):
        from hermes_cli.gateway_runtime_service_identity import LogonOnlyTask, verify_windows_task
        unverified = "service_identity_unverified"
        definition = query(unverified, "schtasks.exe", "/Query", "/TN", name, "/XML")
        # By path: Git for Windows' GNU whoami (rejects /USER) can come first by bare name (#157356).
        accounts = list(csv.reader(io.StringIO(query(unverified, "whoami.exe", "/USER", "/FO", "CSV", "/NH",
                                                     executable=system_tool("whoami.exe")))))
        if len(accounts) != 1 or len(accounts[0]) != 2:
            raise RuntimeStartError("service_identity_unverified", detail=(
                f"whoami.exe /USER printed {len(accounts)} row(s) of {[len(row) for row in accounts]} field(s), "
                "expected one account and SID"))
        try:
            _verify_binding(verify_windows_task, definition, home, *accounts[0], task_name=name)
        except LogonOnlyTask:
            # The registration installers made before the wscript launcher still runs this home's .cmd
            # wrapper, with a logon trigger and no restart policy. Running it would open a console
            # window, so it is left for the next logon like a Startup-folder entry (below). Re-registering
            # it is `hermes gateway start` / `install`, never client startup.
            return None
        if launcher_blocked(home, name):
            # A Store install with its app execution alias off (else the repair above replaced this
            # launcher): the task cannot start Python inside the package, the unmanaged start can.
            return None
        return ExistingService("windows", ("schtasks.exe", "/Run", "/TN", name))
    # A Startup-folder entry (the fallback when Scheduled Task install was declined/blocked) is login
    # persistence only, with no start verb or identity to verify. Starting a stopped owner is the
    # same detached direct spawn manual `hermes gateway start` uses beside it; the unmanaged path
    # pins the explicit home and refuses a job-bound (no-breakaway) child, and the runtime lock
    # plus host attach arbitrate against the entry firing again at the next login.
    return None


def _no_supervisor(home: Path, deadline: float) -> None:
    """Android/Termux has no service manager (main refuses `gateway install/start` there and says
    "Run manually: hermes gateway"): an unmanaged detached start is its only owner. Python 3.13+
    reports ``sys.platform == "android"``; older Termux interpreters report linux and reach the
    systemd probe, which finds no unit and lands on the same unmanaged start."""


def discover_existing_gateway_service(home: Path, *, deadline: float) -> ExistingService | None:
    from hermes_cli.service_manager import _s6_running

    backend = _s6 if _s6_running() else {"linux": _systemd, "darwin": _launchd, "win32": _windows,
                                         "android": _no_supervisor}.get(sys.platform)
    if backend is None:
        raise RuntimeStartError("unsupported_supervisor_platform")
    try:
        return backend(home, deadline)
    except subprocess.TimeoutExpired:
        raise TimeoutError from None
    except (OSError, ValueError) as exc:
        raise RuntimeStartError("service_manager_unavailable") from exc


def start_existing_gateway_service(service: ExistingService, *, deadline: float) -> None:
    """Request start once; only live control readiness can establish success."""
    if service.running:
        return
    if service.backend == "s6":
        from hermes_cli.service_manager import S6ServiceManager
        try:
            S6ServiceManager().start(service.start_argv[0])
        except subprocess.TimeoutExpired:
            raise TimeoutError from None
        except (OSError, RuntimeError, ValueError) as exc:
            raise RuntimeStartError("service_start_failed") from exc
        return
    try:
        result = _run(service.start_argv, deadline, encoding=None)
    except subprocess.TimeoutExpired:
        raise TimeoutError from None
    except OSError as exc:
        raise RuntimeStartError("service_start_failed") from exc
    if result.returncode:
        raise RuntimeStartError("service_start_failed")
