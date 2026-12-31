#!/usr/bin/env python3
"""Compare a native-built hermes-slim bundle against a cross-built one (#131).

    python slim/parity_diff.py NATIVE_TREE_OR_ARCHIVE CROSS_TREE_OR_ARCHIVE

Fails with exit code 1 on any missing, extra, or differing file that is not on
the explicit cross-vs-native allowlist (e.g. a dropped package like `nemo-relay`,
missing compiled extension, or mismatched source file). Stdlib only.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

# Paths whose presence or bytes legitimately differ between a native build and a
# Linux cross-build:
# - BUNDLE.json / install-stamp.json: build host metadata / timestamps
# - __pycache__ / *.pyc: bytecode mtime headers & host-vs-target precompile set
# - pm-store/: skipped in cross builds where npm install needs the target's node
# - python/bin/* & python/Scripts/*: uv --target omits host-generated console shims
# - app/.../native/prebuilt/*: macOS helpers, compiled by Xcode natively and by soldr in a cross build
# - *.dist-info/{RECORD,INSTALLER,REQUESTED,direct_url.json}: installer bookkeeping
ALLOWLIST_PRESENCE_GLOBS: tuple[str, ...] = (
    "*/pm-store/*",
    "pm-store/*",
    "*/__pycache__/*",
    "__pycache__/*",
    "*.pyc",
    "*/python/bin/*",
    "python/bin/*",
    "*/python/Scripts/*",
    "python/Scripts/*",
    "*.dist-info/INSTALLER",
    "*.dist-info/REQUESTED",
    "*.dist-info/direct_url.json",
)

ALLOWLIST_CONTENT_GLOBS: tuple[str, ...] = (
    *ALLOWLIST_PRESENCE_GLOBS,
    "*/BUNDLE.json",
    "BUNDLE.json",
    "*/app/install-stamp.json",
    "app/install-stamp.json",
    "*/app/apps/desktop/electron/native/prebuilt/*",
    "*.dist-info/RECORD",
)


def _matches(rel: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(rel, pat) for pat in patterns)


def _sha256(path: Path) -> str:
    if path.is_symlink():
        return f"symlink:{path.readlink()}"
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _collect(root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() or p.is_symlink():
            files[p.relative_to(root).as_posix()] = p
    return files


@dataclass
class ParityReport:
    missing_in_cross: list[str] = field(default_factory=list)
    extra_in_cross: list[str] = field(default_factory=list)
    content_mismatches: list[str] = field(default_factory=list)
    allowlisted: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.missing_in_cross or self.extra_in_cross or self.content_mismatches)

    def format(self) -> str:
        lines = [
            f"parity diff: {'OK' if self.ok else 'FAILED'} "
            f"(missing={len(self.missing_in_cross)}, extra={len(self.extra_in_cross)}, "
            f"mismatch={len(self.content_mismatches)}, allowlisted={len(self.allowlisted)})"
        ]
        for label, items in (
            ("missing in cross", self.missing_in_cross),
            ("extra in cross", self.extra_in_cross),
            ("content mismatch", self.content_mismatches),
        ):
            for item in items[:50]:
                lines.append(f"  [{label}] {item}")
            if len(items) > 50:
                lines.append(f"  [{label}] ... and {len(items) - 50} more")
        return "\n".join(lines)


def diff_trees(
    native_root: Path,
    cross_root: Path,
    *,
    presence_allowlist: tuple[str, ...] = ALLOWLIST_PRESENCE_GLOBS,
    content_allowlist: tuple[str, ...] = ALLOWLIST_CONTENT_GLOBS,
) -> ParityReport:
    native_files = _collect(native_root)
    cross_files = _collect(cross_root)
    report = ParityReport()
    for rel in sorted(set(native_files) | set(cross_files)):
        in_native = rel in native_files
        in_cross = rel in cross_files
        if in_native and not in_cross:
            if _matches(rel, presence_allowlist):
                report.allowlisted.append(f"missing:{rel}")
            else:
                report.missing_in_cross.append(rel)
        elif in_cross and not in_native:
            if _matches(rel, presence_allowlist):
                report.allowlisted.append(f"extra:{rel}")
            else:
                report.extra_in_cross.append(rel)
        else:
            if _sha256(native_files[rel]) != _sha256(cross_files[rel]):
                if _matches(rel, content_allowlist):
                    report.allowlisted.append(f"content:{rel}")
                else:
                    report.content_mismatches.append(rel)
    return report


def _extract_if_archive(path: Path, scratch: Path) -> Path:
    if path.is_dir():
        return path
    dest = scratch / path.name.replace(".", "_")
    dest.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            zf.extractall(dest)
    elif path.name.endswith(".tar.zst"):
        subprocess.run(["tar", "-xf", str(path), "-C", str(dest)], check=True, timeout=600)
    else:
        raise ValueError(f"unsupported bundle input: {path}")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("native", type=Path, help="Native bundle directory or archive (.tar.zst / .zip)")
    ap.add_argument("cross", type=Path, help="Cross-built bundle directory or archive (.tar.zst / .zip)")
    args = ap.parse_args(argv)
    scratch = Path(tempfile.mkdtemp(prefix="hermes-parity-"))
    try:
        native_dir = _extract_if_archive(args.native, scratch)
        cross_dir = _extract_if_archive(args.cross, scratch)
        report = diff_trees(native_dir, cross_dir)
        print(report.format())
        return 0 if report.ok else 1
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
