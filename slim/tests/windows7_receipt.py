"""Verify receipt fields against the files supplied to the current guest run.

The caller must obtain the receipt from its own guest invocation and require
that invocation's success. This check binds that evidence to the exact bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

GUEST = {"schema": 1, "os_version": "6.1.7601", "service_pack": 1, "architecture": "AMD64"}


def sha256(path: Path) -> str:
    with path.open("rb") as artifact:
        return hashlib.file_digest(artifact, "sha256").hexdigest()


def verify_receipt(receipt_path: Path, mode: str, evidence: dict[str, str]) -> None:
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if not isinstance(receipt, dict):
        raise ValueError("guest receipt must be a JSON object")
    for key, expected in {**GUEST, "mode": mode}.items():
        if receipt.get(key) != expected:
            raise ValueError(f"guest receipt field {key} does not match {expected!r}")
    if receipt.get("evidence") != evidence:
        raise ValueError("guest receipt evidence does not match the supplied artifacts or loader status")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    commands = parser.add_subparsers(dest="mode", required=True)
    candidate = commands.add_parser("candidate")
    candidate.add_argument("archive", type=Path)
    candidate.add_argument("setup", type=Path)
    loader = commands.add_parser("loader-fixture")
    loader.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        if args.mode == "candidate":
            archive = sha256(args.archive)
            evidence = {"archive_sha256": archive, "installed_archive_sha256": archive, "setup_sha256": sha256(args.setup)}
        else:
            evidence = {"fixture_sha256": sha256(args.fixture), "ntstatus": "0xC0000139"}
        verify_receipt(args.receipt, args.mode, evidence)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Verified the Windows 7 {args.mode} receipt")


if __name__ == "__main__":
    main()
