"""Pin the runtime and native wheels used by an experimental Windows 7 Slim build."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

RECEIPT = "WIN7-INPUTS.json"


@dataclass(frozen=True)
class WheelSpec:
    package: str
    key: str
    wheel_tag: str
    manifest_rel: str
    dll_name: str
    pyd_prefix: str
    cargo_features: tuple[str, ...] = ()
    abi3: bool = False
    needs_openssl: bool = False
    use_soldr: bool = True
    locked: bool = True


WHEEL_SPECS: dict[str, WheelSpec] = {
    spec.package: spec
    for spec in (
        WheelSpec(
            package="pydantic-core",
            key="pydantic_core",
            wheel_tag="-cp314-cp314-win_amd64.whl",
            manifest_rel="Cargo.toml",
            dll_name="_pydantic_core.dll",
            pyd_prefix="pydantic_core/_pydantic_core.",
        ),
        WheelSpec(
            package="jiter",
            key="jiter",
            wheel_tag="-cp314-cp314-win_amd64.whl",
            manifest_rel="crates/jiter-python/Cargo.toml",
            dll_name="jiter_python.dll",
            pyd_prefix="jiter/jiter.",
        ),
        WheelSpec(
            package="rpds-py",
            key="rpds_py",
            wheel_tag="-cp314-cp314-win_amd64.whl",
            manifest_rel="Cargo.toml",
            dll_name="rpds.dll",
            pyd_prefix="rpds/rpds.",
        ),
        WheelSpec(
            package="watchfiles",
            key="watchfiles",
            wheel_tag="-cp310-abi3-win_amd64.whl",
            manifest_rel="Cargo.toml",
            dll_name="_rust_notify.dll",
            pyd_prefix="watchfiles/_rust_notify",
            abi3=True,
        ),
        WheelSpec(
            package="resvg-py",
            key="resvg_py",
            wheel_tag="-cp310-abi3-win_amd64.whl",
            manifest_rel="Cargo.toml",
            dll_name="resvg_py.dll",
            pyd_prefix="resvg_py/resvg_py",
            abi3=True,
        ),
        WheelSpec(
            package="primp",
            key="primp",
            wheel_tag="-cp310-abi3-win_amd64.whl",
            manifest_rel="crates/primp-python/Cargo.toml",
            dll_name="primp.dll",
            pyd_prefix="primp/primp",
            abi3=True,
            # soldr's Windows zccache wrapper splits spaces inside multi-feature --check-cfg flags.
            use_soldr=False,
        ),
        WheelSpec(
            package="nemo-relay",
            key="nemo_relay",
            wheel_tag="-cp311-abi3-win_amd64.whl",
            manifest_rel="crates/python/Cargo.toml",
            dll_name="_native.dll",
            pyd_prefix="nemo_relay/_native",
            cargo_features=("pyo3/extension-module",),
            abi3=True,
            use_soldr=False,
            # sdist prunes non-Python workspace members referenced in Cargo.lock.
            locked=False,
        ),
        WheelSpec(
            package="cryptography",
            key="cryptography",
            wheel_tag="-cp311-abi3-win_amd64.whl",
            manifest_rel="src/rust/Cargo.toml",
            dll_name="cryptography_rust.dll",
            pyd_prefix="cryptography/hazmat/bindings/_rust",
            abi3=True,
            needs_openssl=True,
        ),
        WheelSpec(
            package="firecrawl-anydoc",
            key="firecrawl_anydoc",
            wheel_tag="-cp310-abi3-win_amd64.whl",
            manifest_rel="python/Cargo.toml",
            dll_name="anydoc_python.dll",
            pyd_prefix="anydoc/_anydoc",
            abi3=True,
        ),
    )
}

SPECS_BY_KEY: dict[str, WheelSpec] = {spec.key: spec for spec in WHEEL_SPECS.values()}


def locked_wheel_filename(spec: WheelSpec, lock_data: dict) -> str:
    """Return the exact upstream wheel filename for *spec* from parsed ``uv.lock``."""
    (package,) = (entry for entry in lock_data["package"] if entry["name"] == spec.package)
    for wheel in package.get("wheels", ()):
        url = wheel["url"]
        if url.endswith(spec.wheel_tag):
            return url.rsplit("/", 1)[-1]
    dist = spec.package.replace("-", "_")
    return f'{dist}-{package["version"]}{spec.wheel_tag}'


def _verify_artifact(manifest_dir: Path, entry: dict, expected_name: str) -> tuple[Path, str]:
    path = (manifest_dir / entry["path"]).resolve()
    if path.name != expected_name:
        raise ValueError(f"expected {expected_name}, found {path.name}")
    with path.open("rb") as payload:
        digest = hashlib.file_digest(payload, "sha256").hexdigest()
    if digest != entry["sha256"]:
        raise ValueError(f"SHA-256 mismatch for {path.name}")
    return path, digest


def load_inputs(manifest: Path, version: str, lock_path: Path) -> tuple[dict[str, Path], dict[str, str]]:
    """Verify the runtime and every supplied rebuilt wheel before staging can consume them."""
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    inputs = json.loads(manifest.read_text(encoding="utf-8"))

    paths: dict[str, Path] = {}
    digests: dict[str, str] = {}

    runtime_name = f"python.{version}.nupkg"
    runtime_path, runtime_digest = _verify_artifact(manifest.parent, inputs["runtime"], runtime_name)
    paths["runtime"] = runtime_path
    digests[runtime_name] = runtime_digest

    # Accept flat wheel keys (pydantic_core, jiter, ...) and optional nested "wheels" dict.
    wheel_entries: dict[str, dict] = {}
    nested = inputs.get("wheels")
    if isinstance(nested, dict):
        wheel_entries.update(nested)
    for key, value in inputs.items():
        if key in ("runtime", "wheels"):
            continue
        if key not in SPECS_BY_KEY:
            raise ValueError(f"unknown Windows 7 candidate input key: {key}")
        wheel_entries[key] = value

    if "pydantic_core" not in wheel_entries:
        raise KeyError("pydantic_core")

    for key, entry in sorted(wheel_entries.items()):
        if key not in SPECS_BY_KEY:
            raise ValueError(f"unknown Windows 7 candidate wheel key: {key}")
        spec = SPECS_BY_KEY[key]
        expected_name = locked_wheel_filename(spec, lock)
        wheel_path, wheel_digest = _verify_artifact(manifest.parent, entry, expected_name)
        paths[key] = wheel_path
        digests[expected_name] = wheel_digest

    return paths, digests


def select_wheels(requirements: Path, wheels: dict[str, Path]) -> None:
    """Replace each locked package's index requirement with its verified Windows 7 wheel."""
    content = requirements.read_text(encoding="utf-8")
    for key, wheel in sorted(wheels.items()):
        if key not in SPECS_BY_KEY:
            raise ValueError(f"unknown Windows 7 wheel key: {key}")
        package = SPECS_BY_KEY[key].package
        pattern = rf"(?m)^{re.escape(package)}==[^\n]+$"
        content, count = re.subn(pattern, lambda _m, p=package, w=wheel: f"{p} @ {w.as_uri()}", content)
        if count != 1:
            raise ValueError(f"expected one {package} requirement, found {count}")
    requirements.write_text(content, encoding="utf-8")


def select_pydantic_wheel(requirements: Path, wheel: Path) -> None:
    """Replace the locked Pydantic Core requirement with its verified wheel."""
    select_wheels(requirements, {"pydantic_core": wheel})


def write_manifest(runtime: Path, wheels_dir: Path, manifest: Path, lock_path: Path) -> dict:
    """Build a verified ``manifest.json`` from a runtime nupkg and directory of rebuilt wheels."""
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    locked_names = {entry["name"] for entry in lock.get("package", ())}
    expected_by_name = {
        locked_wheel_filename(spec, lock): key
        for key, spec in SPECS_BY_KEY.items()
        if spec.package in locked_names
    }
    runtime_sha = (runtime.with_name(runtime.name + ".sha256").read_text(encoding="utf-8").split()[0]).lower()
    payload: dict[str, dict[str, str]] = {
        "runtime": {"path": str(runtime.resolve()), "sha256": runtime_sha},
    }
    for wheel in sorted(wheels_dir.glob("*.whl")):
        key = expected_by_name.get(wheel.name)
        if key is None:
            raise ValueError(f"unexpected wheel in {wheels_dir}: {wheel.name}")
        sha_file = wheel.with_name(wheel.name + ".sha256")
        digest = (sha_file.read_text(encoding="utf-8").split()[0]).lower()
        payload[key] = {"path": str(wheel.resolve()), "sha256": digest}
    if "pydantic_core" not in payload:
        raise ValueError(f"missing rebuilt pydantic-core wheel in {wheels_dir}")
    manifest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def smoke_native_wheels() -> None:
    """Import and exercise every rebuilt Windows 7 Rust PyO3 extension."""
    import anydoc
    import jiter
    import nemo_relay
    import primp
    import resvg_py
    import rpds
    import watchfiles
    from cryptography.hazmat.primitives import hashes
    from pydantic import BaseModel

    class _Sample(BaseModel):
        count: int

    if _Sample(count="7").model_dump() != {"count": 7}:  # type: ignore[arg-type]
        raise AssertionError("pydantic-core validation failed")
    if jiter.from_json(b'{"win7": true}') != {"win7": True}:
        raise AssertionError("jiter JSON parse failed")
    if rpds.HashTrieMap({"k": 7})["k"] != 7:
        raise AssertionError("rpds HashTrieMap failed")
    if not hasattr(watchfiles, "watch"):
        raise AssertionError("watchfiles.watch missing")
    if not hasattr(resvg_py, "svg_to_bytes"):
        raise AssertionError("resvg_py.svg_to_bytes missing")
    if not hasattr(primp, "Client"):
        raise AssertionError("primp.Client missing")
    if not hasattr(nemo_relay, "__file__"):
        raise AssertionError("nemo_relay module invalid")
    if not hasattr(anydoc, "__file__"):
        raise AssertionError("anydoc module invalid")
    digest = hashes.Hash(hashes.SHA256())
    digest.update(b"win7")
    if len(digest.finalize()) != 32:
        raise AssertionError("cryptography SHA256 failed")
    print("All rebuilt Win7 Rust PyO3 wheels imported and exercised successfully")
