#!/usr/bin/env python3
"""Build the locked Pydantic Core wheel's extension for Windows 7 x64."""

from __future__ import annotations

import argparse
from pathlib import Path

from build_win7_wheels import TARGET, TOOLCHAIN, build_wheel, replace_extension

WHEEL_TAG = "-cp314-cp314-win_amd64.whl"

__all__ = ["TARGET", "TOOLCHAIN", "WHEEL_TAG", "build", "replace_extension"]


def build(work: Path, runtime: Path, output: Path) -> Path:
    return build_wheel("pydantic-core", work, runtime, output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("runtime", type=Path, help="Built CPython 3.14 x64 NuGet package")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(build(args.work.resolve(), args.runtime.resolve(), args.output.resolve()))


if __name__ == "__main__":
    main()
