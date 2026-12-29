#!/usr/bin/env python3
"""Prepare pinned CPython 3.14.9 sources for a Windows 7 x64 candidate.

Run on the Windows build host, then run Tools/nuget/build.bat -x64 from
the prepared CPython tree. Sign the resulting runtime before distribution.
"""

from __future__ import annotations

import argparse
import subprocess
import tarfile
import zipfile
from pathlib import Path

from build_bundle import fetch

SOURCE = "https://codeload.github.com/python/cpython/tar.gz/refs/tags/v3.14.9"
SOURCE_SHA256 = "79bda7368e7ac571cc4a0e4048bcfbc6a2765fd037ee282ffdb3dba7e6224d97"
PATCH_BASE = "https://raw.githubusercontent.com/adang1345/PythonVista/c64e7a9adda17cab9ae133a9e2bf6b4ec5144e56/patches"
PATCHES = {
    "add-dll-8.patch": "ea299bae05bd5a70a3966e92ffe2f01089f7d15f30537a4bbb74dac02e59116e",
    "restore-vista-handling-12.patch": "e6f9584a782d8ef164783baae6bfb6a2dc0135d450499fcfbcc13b693b037d30",
    "build-full-installer-8.patch": "c46cf06fe7e7d796a36435e8fc170031c0f6d63d49c849ead7b6dfcd1b8c9950",
    "fix-launcher-2.patch": "169559633008e16d8f4029e3d2e96fee501a25a84d21e7ed126400d99f39875e",
    "fix-tcltk-2.patch": "f155f35c0fa8d74abe39480d876eda3d11aeef374940384e249ea5ea519b1895",
}
PATH_API = "https://github.com/adang1345/api-ms-win-core-path/releases/download/v1.0.0/api-ms-win-core-path.zip"
PATH_API_SHA256 = "422e133ccdf598ffa3c2955524c4d5f95c3c7382d88f76ac838f743ab62238b2"


def prepare(work: Path) -> Path:
    downloads = work / "downloads"
    source = work / "cpython-3.14.9"
    if source.exists():
        raise SystemExit(f"source directory already exists: {source}")
    downloads.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fetch(SOURCE, SOURCE_SHA256, downloads)) as archive:
        archive.extractall(work, filter="data")
    for name, digest in PATCHES.items():
        patch = fetch(f"{PATCH_BASE}/{name}", digest, downloads)
        # Several patches use CRLF context for files that are LF in the tag archive.
        subprocess.run(["git", "apply", "--ignore-space-change", str(patch)], cwd=source, check=True, timeout=60)
    # Prestage the exact dependency so the patched PCbuild helper never fetches 'latest'.
    dest = (source / "externals" / "api-ms-win-core-path").resolve()
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(fetch(PATH_API, PATH_API_SHA256, downloads)) as zf:
        for member in zf.infolist():
            target = (dest / member.filename).resolve()
            if not target.is_relative_to(dest):
                raise SystemExit(f"unsafe zip member path: {member.filename}")
            zf.extract(member, dest)
    return source


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    print(prepare(args.work.resolve()))


if __name__ == "__main__":
    main()
