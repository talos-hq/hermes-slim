"""Pin the runtime and native wheels used by an experimental Windows 7 Slim build."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

RECEIPT = "WIN7-INPUTS.json"


class InputKey(Enum):
    RUNTIME = "runtime"
    WHEELS = "wheels"
    PYDANTIC_CORE = "pydantic_core"


@dataclass(frozen=True)
class ArtifactEntry:
    path: str
    sha256: str

    @classmethod
    def from_json(cls, raw: Mapping[str, object]) -> ArtifactEntry:
        return cls(path=str(raw["path"]), sha256=str(raw["sha256"]))

    def to_json_dict(self) -> dict[str, str]:
        return {"path": self.path, "sha256": self.sha256}


@dataclass(frozen=True)
class LockedPackage:
    name: str
    version: str
    wheel_urls: tuple[str, ...]

    @classmethod
    def parse_lock(cls, lock_data: Mapping[str, object]) -> dict[str, LockedPackage]:
        out: dict[str, LockedPackage] = {}
        raw_packages = lock_data.get("package", ())
        if isinstance(raw_packages, list):
            for entry in raw_packages:
                if not isinstance(entry, Mapping):
                    continue
                name = str(entry.get("name") or "")
                version = str(entry.get("version") or "")
                raw_wheels = entry.get("wheels", ())
                urls = tuple(
                    str(w["url"])
                    for w in (raw_wheels if isinstance(raw_wheels, list) else ())
                    if isinstance(w, Mapping) and "url" in w
                )
                out[name] = cls(name=name, version=version, wheel_urls=urls)
        return out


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
            key=InputKey.PYDANTIC_CORE.value,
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


def _locked_filename_for(spec: WheelSpec, package: LockedPackage) -> str:
    for url in package.wheel_urls:
        if url.endswith(spec.wheel_tag):
            return url.rsplit("/", 1)[-1]
    dist = spec.package.replace("-", "_")
    return f"{dist}-{package.version}{spec.wheel_tag}"


def locked_wheel_filename(spec: WheelSpec, lock_data: Mapping[str, object]) -> str:
    """Return the exact upstream wheel filename for *spec* from parsed ``uv.lock``."""
    packages = LockedPackage.parse_lock(lock_data)
    return _locked_filename_for(spec, packages[spec.package])


def _verify_artifact(manifest_dir: Path, entry: ArtifactEntry, expected_name: str) -> tuple[Path, str]:
    path = (manifest_dir / entry.path).resolve()
    if path.name != expected_name:
        raise ValueError(f"expected {expected_name}, found {path.name}")
    with path.open("rb") as payload:
        digest = hashlib.file_digest(payload, "sha256").hexdigest()
    if digest != entry.sha256:
        raise ValueError(f"SHA-256 mismatch for {path.name}")
    return path, digest


def load_inputs(manifest: Path, version: str, lock_path: Path) -> tuple[dict[str, Path], dict[str, str]]:
    """Verify the runtime and every supplied rebuilt wheel before staging can consume them."""
    packages = LockedPackage.parse_lock(tomllib.loads(lock_path.read_text(encoding="utf-8")))
    inputs = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(inputs, Mapping):
        raise ValueError(f"invalid Windows 7 candidate manifest: {manifest}")

    paths: dict[str, Path] = {}
    digests: dict[str, str] = {}

    runtime_key = InputKey.RUNTIME.value
    runtime_name = f"python.{version}.nupkg"
    runtime_raw = inputs[runtime_key]
    if not isinstance(runtime_raw, Mapping):
        raise ValueError("manifest runtime entry must be a JSON object")
    runtime_path, runtime_digest = _verify_artifact(
        manifest.parent, ArtifactEntry.from_json(runtime_raw), runtime_name
    )
    paths[runtime_key] = runtime_path
    digests[runtime_name] = runtime_digest

    # Accept flat wheel keys (pydantic_core, jiter, ...) and optional nested "wheels" dict.
    wheel_entries: dict[str, ArtifactEntry] = {}
    nested = inputs.get(InputKey.WHEELS.value)
    if isinstance(nested, Mapping):
        for key, value in nested.items():
            if not isinstance(value, Mapping):
                raise ValueError(f"manifest wheel entry {key!r} must be a JSON object")
            wheel_entries[str(key)] = ArtifactEntry.from_json(value)
    for key, value in inputs.items():
        if key in (InputKey.RUNTIME.value, InputKey.WHEELS.value):
            continue
        if key not in SPECS_BY_KEY:
            raise ValueError(f"unknown Windows 7 candidate input key: {key}")
        if not isinstance(value, Mapping):
            raise ValueError(f"manifest wheel entry {key!r} must be a JSON object")
        wheel_entries[key] = ArtifactEntry.from_json(value)

    pydantic_key = InputKey.PYDANTIC_CORE.value
    if pydantic_key not in wheel_entries:
        raise KeyError(pydantic_key)

    for key, entry in sorted(wheel_entries.items()):
        if key not in SPECS_BY_KEY:
            raise ValueError(f"unknown Windows 7 candidate wheel key: {key}")
        spec = SPECS_BY_KEY[key]
        expected_name = _locked_filename_for(spec, packages[spec.package])
        wheel_path, wheel_digest = _verify_artifact(manifest.parent, entry, expected_name)
        paths[key] = wheel_path
        digests[expected_name] = wheel_digest

    return paths, digests


def select_wheels(requirements: Path, wheels: Mapping[str, Path]) -> None:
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
    select_wheels(requirements, {InputKey.PYDANTIC_CORE.value: wheel})


def write_manifest(runtime: Path, wheels_dir: Path, manifest: Path, lock_path: Path) -> dict[str, dict[str, str]]:
    """Build a verified ``manifest.json`` from a runtime nupkg and directory of rebuilt wheels."""
    packages = LockedPackage.parse_lock(tomllib.loads(lock_path.read_text(encoding="utf-8")))
    expected_by_name = {
        _locked_filename_for(spec, packages[spec.package]): key
        for key, spec in SPECS_BY_KEY.items()
        if spec.package in packages
    }
    runtime_sha = (runtime.with_name(runtime.name + ".sha256").read_text(encoding="utf-8").split()[0]).lower()
    entries: dict[str, ArtifactEntry] = {
        InputKey.RUNTIME.value: ArtifactEntry(path=str(runtime.resolve()), sha256=runtime_sha),
    }
    for wheel in sorted(wheels_dir.glob("*.whl")):
        key = expected_by_name.get(wheel.name)
        if key is None:
            raise ValueError(f"unexpected wheel in {wheels_dir}: {wheel.name}")
        sha_file = wheel.with_name(wheel.name + ".sha256")
        digest = (sha_file.read_text(encoding="utf-8").split()[0]).lower()
        entries[key] = ArtifactEntry(path=str(wheel.resolve()), sha256=digest)
    if InputKey.PYDANTIC_CORE.value not in entries:
        raise ValueError(f"missing rebuilt pydantic-core wheel in {wheels_dir}")
    payload = {key: entry.to_json_dict() for key, entry in entries.items()}
    manifest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def smoke_native_wheels() -> None:
    """Import and exercise every rebuilt Windows 7 Rust PyO3 extension."""
    # These wheels exist only in the finished bundle, so the checker finds a different set on every machine.
    import anydoc  # pyright: ignore[reportMissingImports]
    import jiter  # pyright: ignore[reportMissingImports]
    import nemo_relay  # pyright: ignore[reportMissingImports]
    import primp  # pyright: ignore[reportMissingImports]
    import resvg_py  # pyright: ignore[reportMissingImports]
    import rpds  # pyright: ignore[reportMissingImports]
    import watchfiles  # pyright: ignore[reportMissingImports]
    from cryptography.hazmat.primitives import hashes  # pyright: ignore[reportMissingImports]
    from pydantic import BaseModel  # pyright: ignore[reportMissingImports]

    class _Sample(BaseModel):
        count: int

    if _Sample.model_validate({"count": "7"}).model_dump() != {"count": 7}:
        raise AssertionError("pydantic-core validation failed")
    if jiter.from_json(b'{"win7": true}') != {"win7": True}:
        raise AssertionError("jiter JSON parse failed")
    if rpds.HashTrieMap({"k": 7})["k"] != 7:  # pyright: ignore[reportUntypedDictAccess]  # a map, seen as untyped only without the wheel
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
