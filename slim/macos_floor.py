#!/usr/bin/env python3
"""The oldest macOS a bundle runs on, checked against every Mach-O it ships.

    python3 slim/macos_floor.py path/to/hermes-slim

A binary built for a newer macOS than the Mac it lands on dies in dyld with a missing symbol, so
install.sh and the .pkg refuse Macs below INSTALL_FLOOR and warn below NODE_FLOOR. Raising a pin
can silently raise what the bundle needs; this fails the build until those checks move with it.
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

try:
    from slim import binary_headers
except ImportError:
    import binary_headers

# Interpreter, wheels, tools: the hermes command and the gateway. install.sh, distribution.xml.in.
INSTALL_FLOOR = (11, 0)
# PM's Node: the desktop app build, dashboard and TUI. install.sh, hermes_cli/main_desktop.py.
NODE_FLOOR = (13, 5)

_FAT_MAGIC = b"\xca\xfe\xba\xbe"
_MACHO_MAGIC = b"\xcf\xfa\xed\xfe"
_MAX_FAT_SLICES = 8  # Java class files share the fat magic; their "count" is a version >= 45.


def _slices(data: bytes) -> list[bytes]:
    if data[:4] == _MACHO_MAGIC:
        return [data]
    if data[:4] != _FAT_MAGIC or len(data) < 8:
        return []
    count = struct.unpack_from(">I", data, 4)[0]
    if count > _MAX_FAT_SLICES:
        return []
    ranges = [struct.unpack_from(">II", data, 8 + 20 * i + 8) for i in range(count)]
    return [data[offset:offset + size] for offset, size in ranges]


def too_new(bundle: Path) -> list[str]:
    """Every shipped Mach-O that needs a newer macOS than the installers promise."""
    found: list[str] = []
    for path in sorted(bundle.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4) not in (_MACHO_MAGIC, _FAT_MAGIC):
                continue
        rel = path.relative_to(bundle)
        floor = NODE_FLOOR if rel.parts[0] == "pm-store" and rel.parts[1].startswith("node-") else INSTALL_FLOOR
        for data in _slices(path.read_bytes()):
            minos = binary_headers.parse_macho_64(data).minos
            if minos is not None and minos[:2] > floor:
                found.append(f"{rel.as_posix()} needs macOS {minos[0]}.{minos[1]}, floor is {floor[0]}.{floor[1]}")
    return found


def check(bundle: Path) -> None:
    if found := too_new(bundle):
        raise SystemExit("the bundle needs a newer macOS than its installers allow:\n  " + "\n  ".join(found))


if __name__ == "__main__":
    check(Path(sys.argv[1]))
