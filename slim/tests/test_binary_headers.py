"""Unit tests for slim/binary_headers.py (Issue #130 Mach-O, static ELF, and PE header gates).

    python -m unittest slim/tests/test_binary_headers.py -v
"""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO / "slim"))
import binary_headers as bh


def _make_macho(*, cputype: int, minos: tuple[int, int, int] | None, dylibs: list[str]) -> bytes:
    cmds: list[bytes] = []
    if minos is not None:
        packed_minos = (minos[0] << 16) | (minos[1] << 8) | minos[2]
        # LC_BUILD_VERSION (0x32), cmdsize=24, platform=1 (macOS), minos, sdk, ntools=0
        cmds.append(struct.pack("<IIIIII", 0x32, 24, 1, packed_minos, packed_minos, 0))
    for lib in dylibs:
        raw = lib.encode("utf-8") + b"\x00"
        pad = (8 - (len(raw) % 8)) % 8
        cmdsize = 24 + len(raw) + pad
        cmds.append(struct.pack("<IIIIII", 0x0C, cmdsize, 24, 0, 0, 0) + raw + b"\x00" * pad)
    payload = b"".join(cmds)
    header = struct.pack("<IIIIIIII", 0xFEEDFACF, cputype, 0, 2, len(cmds), len(payload), 0, 0)
    return header + payload


def _make_elf(*, machine: int, ph_types: list[int]) -> bytes:
    # 64-bit LE ELF header (64 bytes) followed immediately by program headers (56 bytes each).
    e_ident = b"\x7fELF" + bytes([2, 1, 1]) + b"\x00" * 9
    header = e_ident + struct.pack(
        "<HHIQQQIHHHHHH",
        2,              # e_type = ET_EXEC
        machine,        # e_machine
        1,              # e_version
        0,              # e_entry
        64,             # e_phoff
        0,              # e_shoff
        0,              # e_flags
        64,             # e_ehsize
        56,             # e_phentsize
        len(ph_types),  # e_phnum
        0, 0, 0,
    )
    phs = b"".join(struct.pack("<IIQQQQQQ", pt, 0, 0, 0, 0, 0, 0, 0) for pt in ph_types)
    return header + phs


def _make_pe(*, machine: int = 0x8664, opt_magic: int = 0x20B) -> bytes:
    dos = bytearray(0x40)
    dos[:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x40)
    pe = b"PE\x00\x00" + struct.pack("<HHIIIHH", machine, 0, 0, 0, 0, 0, 0) + struct.pack("<H", opt_magic)
    return bytes(dos) + pe


class BinaryHeaderTests(unittest.TestCase):
    def _check(self, raw: bytes, target: str, **kwargs) -> list[str]:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bin"
            p.write_bytes(raw)
            return bh.verify_binary(p, target, **kwargs)

    def test_macho_rejects_wrong_minos_non_system_dylib_and_wrong_arch(self):
        # Deliberately wrong minos (26.0 instead of 11.0)
        bad_minos = _make_macho(cputype=bh._CPU_TYPE_ARM64, minos=(26, 0, 0), dylibs=["/usr/lib/libSystem.B.dylib"])
        errs = self._check(bad_minos, "darwin-arm64", minos="11.0")
        self.assertTrue(any("26.0.0" in e for e in errs), errs)

        # Deliberately disallowed Homebrew dylib
        bad_lib = _make_macho(
            cputype=bh._CPU_TYPE_X86_64, minos=(11, 0, 0),
            dylibs=["/usr/lib/libSystem.B.dylib", "/opt/homebrew/lib/libzstd.1.dylib"],
        )
        errs = self._check(bad_lib, "darwin-x64", minos="11.0")
        self.assertTrue(any("/opt/homebrew" in e for e in errs), errs)

        # Wrong architecture (x86_64 checked as darwin-arm64)
        wrong_cpu = _make_macho(cputype=bh._CPU_TYPE_X86_64, minos=(11, 0, 0), dylibs=["/usr/lib/libSystem.B.dylib"])
        errs = self._check(wrong_cpu, "darwin-arm64", minos="11.0")
        self.assertTrue(any("cputype" in e for e in errs), errs)

    def test_macho_accepts_valid_minos_and_system_dylibs(self):
        good_arm = _make_macho(cputype=bh._CPU_TYPE_ARM64, minos=(11, 0, 0), dylibs=["/usr/lib/libSystem.B.dylib"])
        self.assertEqual(self._check(good_arm, "darwin-arm64", minos="11.0"), [])
        good_x64 = _make_macho(cputype=bh._CPU_TYPE_X86_64, minos=(11, 0, 0), dylibs=["/usr/lib/libSystem.B.dylib"])
        self.assertEqual(self._check(good_x64, "darwin-x64", minos="11.0"), [])

    def test_elf_rejects_dynamic_and_wrong_arch_and_accepts_static_musl(self):
        dynamic_elf = _make_elf(machine=bh._EM_X86_64, ph_types=[1, bh._PT_INTERP, bh._PT_DYNAMIC])
        errs = self._check(dynamic_elf, "linux-x64")
        self.assertTrue(any("dynamically linked" in e for e in errs), errs)

        wrong_arch = _make_elf(machine=bh._EM_X86_64, ph_types=[1])
        errs = self._check(wrong_arch, "linux-arm64")
        self.assertTrue(any("machine" in e for e in errs), errs)

        static_x64 = _make_elf(machine=bh._EM_X86_64, ph_types=[1])
        self.assertEqual(self._check(static_x64, "linux-x64"), [])
        static_arm = _make_elf(machine=bh._EM_AARCH64, ph_types=[1])
        self.assertEqual(self._check(static_arm, "linux-arm64"), [])

    def test_pe_checks_x64_pe32plus(self):
        self.assertEqual(self._check(_make_pe(), "win32-x64"), [])
        self.assertTrue(self._check(_make_pe(machine=0x014C), "win32-x64"))
        self.assertTrue(self._check(b"not a pe", "win32-x64"))


if __name__ == "__main__":
    unittest.main()
