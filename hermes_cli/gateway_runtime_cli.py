"""Machine-readable ensure/attach boundary. Only ``attach`` prints a credential: its one ticket."""
from contextlib import redirect_stdout
from dataclasses import asdict
import json
import math
from pathlib import Path
import sys

INVALID_INVOCATION = {"state": "inaccessible", "reason_code": "invalid_invocation", "endpoint": None}


def ensure_exit_code(result) -> int:
    if result.reason_code == "deadline":
        return 5
    if result.reason_code in {"authorization", "profile_mismatch", "gateway_elevated", "gateway_other_session"}:
        return 4
    return {"ready": 0, "incompatible": 3, "draining": 6,
            "inaccessible": 7, "conflict": 7, "starting": 5, "absent": 5}[result.state]


def _external_service_homes(result, home: Path | None = None) -> tuple[Path, list[Path]]:
    """Return ``(owner_home, homes_to_check)`` for external-service detection.

    For a served secondary, ``endpoint.control_home`` is the multiplexer root whose unit owns the
    live gateway process; otherwise the endpoint's own ``profile_id`` or the caller's ``home`` is.
    """
    from hermes_constants import get_default_hermes_root, get_hermes_home

    endpoint = getattr(result, "endpoint", None)
    control_home = Path(endpoint.control_home) if endpoint and endpoint.control_home else None
    profile_home = Path(endpoint.profile_id) if endpoint and endpoint.profile_id else None
    explicit_home = Path(home) if home is not None else None
    owner_home = control_home or profile_home or explicit_home or get_hermes_home()

    candidates: list[Path] = []
    for candidate in (owner_home, profile_home, explicit_home):
        if candidate is not None and candidate not in candidates:
            candidates.append(candidate)
    try:
        root = get_default_hermes_root(home=owner_home)
    except Exception:  # health: allow BLE001 -- an unresolvable root checks only the known homes
        root = None
    if root is not None and root not in candidates:
        candidates.append(root)
    return owner_home, candidates


def _is_external_service(result, home: Path | None = None) -> bool:
    """True when the target home is distro-managed or supervised by an external/packaged systemd
    unit, so Desktop does not auto-restart it on client-side code skew (#253)."""
    from hermes_constants import get_managed_system

    owner_home, candidates = _external_service_homes(result, home)
    for candidate in candidates:
        try:
            if get_managed_system(candidate) is not None:
                return True
        except Exception:  # health: allow BLE001 -- probe failure degrades safely to False
            continue
    try:
        from hermes_cli import gateway as gw
        if not gw.supports_systemd_services():
            return False
        from hermes_cli.gateway_service_unit_owner import external_owner_unit
        from hermes_scope import push_state
        with push_state(home=str(owner_home)):
            return external_owner_unit() is not None
    except Exception:  # health: allow BLE001 -- non-systemd hosts or probe failures degrade safely to False
        return False


def _verdict_payload(result, home: Path | None = None) -> dict:
    payload = asdict(result)
    if result.endpoint:
        from hermes_cli.gateway_runtime import endpoint_payload
        payload["endpoint"] = endpoint_payload(result.endpoint)
    # The code THIS client (and any gateway it starts) runs, resolved exactly like the owner's
    # ``endpoint.code_sha``: a client that sees them differ is attached to a gateway that
    # outlived ``hermes update`` and must restart it rather than re-attach.
    from hermes_cli.version_info import get_code_identity
    payload["client_code_sha"] = get_code_identity().get("sha")
    payload["external_service"] = bool(_is_external_service(result, home=home))
    return payload


def _emit(payload, code) -> None:
    print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    raise SystemExit(code)


def cmd_gateway_ensure(args) -> None:
    from hermes_constants import get_hermes_home
    from hermes_cli.gateway_runtime import ensure_gateway_runtime

    try:
        # Legacy imported utilities can print; protocol stdout belongs only to us.
        with redirect_stdout(sys.stderr):
            home = get_hermes_home()
            result = ensure_gateway_runtime(home, timeout=float(args.timeout))
            payload, code = _verdict_payload(result, home=home), ensure_exit_code(result)
    except (ValueError, TypeError):
        payload, code = INVALID_INVOCATION, 2
    _emit(payload, code)


def cmd_gateway_attach(args) -> None:
    """``ensure``'s verdict plus, once attachable, the owner's WebSocket ``url``, its ``protocol``,
    the dial ``protocols`` and one single-use ``ticket`` for this profile. A refusal adds the
    ``message`` Ink's bootstrap shows (``gateway <state>: <reason>`` lines) and exits like ensure.
    Every reply carries ``start_context.windows_service_session``."""
    from hermes_constants import get_hermes_home
    from hermes_cli.gateway_client import GATEWAY_WS_PROTOCOL, gateway_ws_target
    from hermes_cli.gateway_runtime import GatewayDiscovery
    from hermes_cli.gateway_runtime_attach import (SERVICE_SESSION_START_WARNING, GatewayAttach, TicketUnavailable,
                                                   attach_gateway, failure_message, scrub_client_launch_env,
                                                   windows_service_session)

    # Where a gateway THIS call starts would run, so a remote client can decide not to ask for one.
    service_session = windows_service_session()
    start_context = {"start_context": {"windows_service_session": service_session}}
    try:
        timeout = float(args.timeout)
    except ValueError:
        timeout = math.nan
    if not math.isfinite(timeout) or timeout <= 0:
        _emit({**INVALID_INVOCATION, **start_context}, 2)
    if args.start and service_session:
        print(SERVICE_SESSION_START_WARNING, file=sys.stderr)
    scrub_client_launch_env()
    with redirect_stdout(sys.stderr):
        home = get_hermes_home()
        try:
            attached = attach_gateway(home, start=args.start, recover=args.recover, timeout=timeout)
        except TicketUnavailable as exc:
            # Attachable at discovery, then no ticket (the owner went away or refused the grant).
            attached = GatewayAttach(GatewayDiscovery("inaccessible", reason_code="ticket_unavailable",
                                                      detail=exc.detail or exc.reason))
        payload = {**_verdict_payload(attached.receipt, home=home), **start_context}
    if attached.ticket is None:
        message = failure_message(attached.receipt)
        print(message, file=sys.stderr)
        _emit({**payload, "message": message}, ensure_exit_code(attached.receipt))
    url, protocols = gateway_ws_target(attached.receipt.endpoint, attached.ticket)
    _emit({**payload, "url": url, "protocol": GATEWAY_WS_PROTOCOL, "protocols": protocols,
           "ticket": attached.ticket}, 0)


def cmd_gateway_service_status(args) -> None:
    """``gateway service-status --json``: one read-only JSON line; never starts or installs."""
    from hermes_cli.gateway_setup_service import service_status

    try:
        with redirect_stdout(sys.stderr):
            payload, code = service_status(), 0
    except Exception as exc:  # health: allow BLE001 -- machine boundary: any probe failure is one JSON line
        print(f"gateway service-status: {exc}", file=sys.stderr)
        payload = {"available": False, "backend": None, "installed": False, "enabled": False, "choice": None,
                   "managed": False, "reason": "error"}
        code = 1
    _emit(payload, code)


def answer_service_status_early(argv: list[str]) -> None:
    """``hermes gateway service-status [--json]`` answers from ``hermes_cli.main`` right after profile
    resolution, before startup logging and boot maintenance create anything under HERMES_HOME."""
    if argv[:2] == ["gateway", "service-status"] and set(argv[2:]) <= {"--json"}:
        cmd_gateway_service_status(None)
