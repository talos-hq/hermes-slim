"""Pin the runtime and native wheel used by an experimental Windows 7 Slim build."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from pathlib import Path

RECEIPT = "WIN7-INPUTS.json"


def load_inputs(manifest: Path, version: str, lock_path: Path) -> tuple[dict[str, Path], dict[str, str]]:
    """Verify both artifacts before the bundle builder can consume either."""
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    package, = (item for item in lock["package"] if item["name"] == "pydantic-core")
    names = {
        "runtime": f"python.{version}.nupkg",
        "pydantic_core": f'pydantic_core-{package["version"]}-cp314-cp314-win_amd64.whl',
    }
    inputs = json.loads(manifest.read_text(encoding="utf-8"))
    paths, digests = {}, {}
    for key, name in names.items():
        entry = inputs[key]
        path = (manifest.parent / entry["path"]).resolve()
        if path.name != name:
            raise ValueError(f"expected {name}, found {path.name}")
        with path.open("rb") as payload:
            digest = hashlib.file_digest(payload, "sha256").hexdigest()
        if digest != entry["sha256"]:
            raise ValueError(f"SHA-256 mismatch for {path.name}")
        paths[key] = path
        digests[name] = digest
    return paths, digests


def select_pydantic_wheel(requirements: Path, wheel: Path) -> None:
    """Replace the locked package's index requirement with its verified wheel."""
    content = requirements.read_text(encoding="utf-8")
    result, count = re.subn(
        r"(?m)^pydantic-core==[^\n]+$", lambda _: f"pydantic-core @ {wheel.as_uri()}", content
    )
    if count != 1:
        raise ValueError(f"expected one Pydantic Core requirement, found {count}")
    requirements.write_text(result, encoding="utf-8")
