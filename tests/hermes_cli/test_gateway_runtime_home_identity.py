"""Endpoint discovery matches served homes by canonical identity on BOTH sides.

``_canonical_home`` resolves symlinks and case-folds (Windows ``normcase``). A caller
passing an un-canonicalized spelling of the same directory (the managed worker's
``WorkerRPC``, a symlinked HERMES_HOME) must still find its owner; otherwise the worker
sees ``profile_mismatch`` -> ``owner_unavailable`` although the daemon is ready.
"""
import os
from pathlib import Path

import pytest


def _ready_payload(home: str) -> dict:
    return {'runtime_protocol': 1, 'state': 'ready', 'instance_id': 'inst', 'authority_epoch': 3,
            'capabilities': ['session-authority-v1'], 'api_origin': 'http://127.0.0.1:4321',
            'supervisor': 'none', 'served_profiles': [{'profile_id': home, 'home': home}]}


def test_endpoint_matches_served_home_under_any_canonical_spelling(tmp_path):
    from hermes_cli.gateway_runtime import _canonical_home, _endpoint
    real = tmp_path / 'real-home'
    real.mkdir()
    served = str(real.resolve())
    spellings = [real, Path(served), Path(_canonical_home(served))]
    if os.name == 'nt':
        spellings.append(Path(served.swapcase()))
    else:
        link = tmp_path / 'link-home'
        link.symlink_to(real, target_is_directory=True)
        spellings.append(link)
    for home in spellings:
        discovery = _endpoint(_ready_payload(served), home)
        assert discovery.state == 'ready', (home, discovery)
        assert discovery.endpoint.profile_id == served
    # A different directory is still refused: canonical matching is not prefix or fuzzy matching.
    other = tmp_path / 'other-home'
    other.mkdir()
    assert _endpoint(_ready_payload(served), other).reason_code == 'profile_mismatch'
    assert _endpoint(_ready_payload(served), Path(served + '-suffix')).reason_code == 'profile_mismatch'


def test_ready_endpoint_carries_the_owner_boot_commit(tmp_path):
    """`gateway ensure --json` publishes the code the owner BOOTED from, so Desktop can restart a
    gateway that outlived `hermes update` instead of re-attaching it forever (503 Restart required)."""
    from hermes_cli.gateway_runtime import _endpoint
    home = tmp_path / 'home'
    home.mkdir()
    served = str(home.resolve())
    sha = '0123456789abcdef0123456789abcdef01234567'
    assert _endpoint({**_ready_payload(served), 'code_sha': sha}, home).endpoint.code_sha == sha
    # An owner that cannot name its code (non-git, unreadable stamp) or answers garbage is unknown, not a mismatch.
    assert _endpoint(_ready_payload(served), home).endpoint.code_sha is None
    assert _endpoint({**_ready_payload(served), 'code_sha': ['x']}, home).endpoint.code_sha is None


def test_identify_and_endpoint_expose_install_code_sha(tmp_path, monkeypatch):
    """`identify` and `GatewayEndpoint` carry the owner's current on-disk `install_code_sha`
    separately from its boot `code_sha`, omitting it on older gateways that do not publish it (#253)."""
    from gateway import control_resolve, control_socket, status as gateway_status
    from hermes_cli.gateway_runtime import _endpoint, endpoint_payload

    boot_sha = 'a' * 40
    install_sha = 'b' * 40
    monkeypatch.setattr(gateway_status, '_get_code_identity_fields',
                        lambda: {'code_sha': boot_sha, 'code_version': '1.0.0'})
    monkeypatch.setattr(control_resolve, '_install_code_sha', lambda: install_sha)

    identified = control_socket.build_identify_payload()
    assert identified['code_sha'] == boot_sha
    assert identified['install_code_sha'] == install_sha

    home = tmp_path / 'home'
    home.mkdir()
    served = str(home.resolve())
    with_install = _endpoint({**_ready_payload(served), 'code_sha': boot_sha, 'install_code_sha': install_sha}, home)
    assert with_install.endpoint.install_code_sha == install_sha
    assert endpoint_payload(with_install.endpoint)['install_code_sha'] == install_sha

    # Older gateway without install_code_sha (or invalid value) stays None and omitted from wire payload.
    legacy = _endpoint({**_ready_payload(served), 'code_sha': boot_sha}, home)
    assert legacy.endpoint.install_code_sha is None
    assert 'install_code_sha' not in endpoint_payload(legacy.endpoint)
    assert _endpoint({**_ready_payload(served), 'install_code_sha': ['bad']}, home).endpoint.install_code_sha is None


def test_verdict_payload_marks_distro_managed_home_as_external_service(tmp_path, monkeypatch):
    """`_verdict_payload` marks distro-managed homes (including a served profile's multiplexer root)
    as `external_service: True` so Desktop never auto-restarts them on client-side skew (#253)."""
    from hermes_cli import gateway as gw
    from hermes_cli.gateway_runtime import _endpoint
    from hermes_cli.gateway_runtime_cli import _verdict_payload

    monkeypatch.delenv('HERMES_MANAGED', raising=False)
    monkeypatch.setattr(gw, 'supports_systemd_services', lambda: False)

    unmanaged = tmp_path / 'unmanaged'
    unmanaged.mkdir()
    result = _endpoint(_ready_payload(str(unmanaged.resolve())), unmanaged)
    assert _verdict_payload(result)['external_service'] is False

    managed_root = tmp_path / 'managed-root'
    secondary = managed_root / 'profiles' / 'work'
    secondary.mkdir(parents=True)
    (managed_root / '.managed').write_text('nixos\n', encoding='utf-8')
    served_secondary = _endpoint(
        _ready_payload(str(secondary.resolve())), secondary, control_home=managed_root.resolve()
    )
    assert _verdict_payload(served_secondary)['external_service'] is True


def test_verdict_payload_marks_external_systemd_owner_unit_as_external_service(tmp_path, monkeypatch):
    """On systemd hosts, an external/packaged systemd unit owning the gateway's home sets
    `external_service: True`; non-systemd hosts and probe failures degrade safely to False (#253)."""
    from hermes_cli import gateway as gw, gateway_service_unit_owner as unit_owner
    from hermes_cli.gateway_runtime import _endpoint
    from hermes_cli.gateway_runtime_cli import _verdict_payload
    from hermes_constants import get_hermes_home

    monkeypatch.delenv('HERMES_MANAGED', raising=False)
    root = tmp_path / 'root'
    secondary = root / 'profiles' / 'ops'
    secondary.mkdir(parents=True)
    result = _endpoint(_ready_payload(str(secondary.resolve())), secondary, control_home=root.resolve())

    seen_homes: list[Path] = []
    monkeypatch.setattr(gw, 'supports_systemd_services', lambda: True)

    def _fake_owner():
        seen_homes.append(get_hermes_home())
        return ('hermes-gateway.service', 'user')

    monkeypatch.setattr(unit_owner, 'external_owner_unit', _fake_owner)
    assert _verdict_payload(result)['external_service'] is True
    assert seen_homes == [root.resolve()]

    # Probe failure degrades safely to False instead of crashing `gateway ensure --json`.
    monkeypatch.setattr(unit_owner, 'external_owner_unit', lambda: (_ for _ in ()).throw(RuntimeError('boom')))
    assert _verdict_payload(result)['external_service'] is False

    # Non-systemd host never probes systemd and reports False.
    monkeypatch.setattr(gw, 'supports_systemd_services', lambda: False)
    monkeypatch.setattr(unit_owner, 'external_owner_unit', lambda: ('hermes-gateway.service', 'user'))
    assert _verdict_payload(result)['external_service'] is False
