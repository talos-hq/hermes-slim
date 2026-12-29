#!/usr/bin/env python3
"""Stdlib-only Mach-O, ELF, and PE header checks for cross-built Slim helpers.

    python3 slim/binary_headers.py --target darwin-arm64 [--minos 11.0] dist/zstd-darwin-arm64

Runs on Linux with no `otool` or `readelf` needed so cross-compiled helpers
(`slim/build_zstd.sh`, `hermes-slim/wheels`) can verify deployment targets,
linked dylibs, static ELF linking, and target architecture right on the build host.
"""

from __future__ import annotations

import argparse
import struct
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

# Mach-O constants
_MH_MAGIC_64 = 0xFEEDFACF
_MH_CIGAM_64 = 0xCFFAEDFE
_FAT_MAGIC = 0xCAFEBABE
_FAT_CIGAM = 0xBEBAFECA
_CPU_TYPE_X86_64 = 0x01000007
_CPU_TYPE_ARM64 = 0x0100000C
_LC_LOAD_DYLIB = 0x0C
_LC_LOAD_WEAK_DYLIB = 0x80000018
_LC_REEXPORT_DYLIB = 0x8000001F
_LC_LAZY_LOAD_DYLIB = 0x20
_LC_VERSION_MIN_MACOSX = 0x24
_LC_BUILD_VERSION = 0x32
_DYLIB_CMDS = frozenset({_LC_LOAD_DYLIB, _LC_LOAD_WEAK_DYLIB, _LC_REEXPORT_DYLIB, _LC_LAZY_LOAD_DYLIB})
_ALLOWED_MACOS_PREFIXES = ("/usr/lib/", "/System/Library/")

# ELF constants
_ELF_MAGIC = b"\x7fELF"
_EM_X86_64 = 62
_EM_AARCH64 = 183
_PT_DYNAMIC = 2
_PT_INTERP = 3
_DT_NULL = 0
_DT_NEEDED = 1

# PE constants
_PE_MACHINE_AMD64 = 0x8664
_PE_MAGIC_PE32PLUS = 0x20B


class SlimTarget(Enum):
    DARWIN_ARM64 = "darwin-arm64"
    DARWIN_X64 = "darwin-x64"
    LINUX_X64 = "linux-x64"
    LINUX_ARM64 = "linux-arm64"
    LINUX_X64_MUSL = "linux-x64-musl"
    WIN32_X64 = "win32-x64"

    @classmethod
    def parse(cls, raw: str) -> SlimTarget | None:
        for member in cls:
            if member.value == raw:
                return member
        return None


class Endianness(Enum):
    LITTLE = "<"
    BIG = ">"


@dataclass(frozen=True)
class MachOInfo:
    cputype: int
    dylibs: tuple[str, ...]
    minos: tuple[int, int, int] | None


@dataclass(frozen=True)
class ElfInfo:
    machine: int
    is_static: bool
    ph_types: tuple[int, ...]
    has_needed: bool


@dataclass(frozen=True)
class PeInfo:
    machine: int
    magic: int


def parse_macho_64(data: bytes) -> MachOInfo:
    """Parse a thin 64-bit Mach-O binary into a :class:`MachOInfo`."""
    if len(data) < 32:
        raise ValueError("truncated Mach-O header")
    magic = struct.unpack_from(">I", data, 0)[0]
    if magic in (_FAT_MAGIC, _FAT_CIGAM):
        raise ValueError("fat/universal Mach-O binary not supported by thin check")
    le_magic = struct.unpack_from("<I", data, 0)[0]
    if le_magic == _MH_MAGIC_64:
        endian = Endianness.LITTLE
    elif magic == _MH_MAGIC_64:
        endian = Endianness.BIG
    else:
        raise ValueError(f"not a 64-bit Mach-O binary (magic=0x{le_magic:08x})")

    prefix = endian.value
    cputype, _cpusubtype, _filetype, ncmds, sizeofcmds, _flags, _reserved = struct.unpack_from(
        f"{prefix}IIIIIII", data, 4
    )
    offset = 32
    end = offset + sizeofcmds
    if end > len(data):
        raise ValueError("Mach-O load commands extend past EOF")

    dylibs: list[str] = []
    minos: tuple[int, int, int] | None = None
    for _ in range(ncmds):
        if offset + 8 > end:
            raise ValueError("truncated Mach-O load command")
        cmd, cmdsize = struct.unpack_from(f"{prefix}II", data, offset)
        if cmdsize < 8 or offset + cmdsize > end:
            raise ValueError(f"invalid Mach-O load command size {cmdsize}")
        if cmd in _DYLIB_CMDS and cmdsize >= 24:
            str_off = struct.unpack_from(f"{prefix}I", data, offset + 8)[0]
            if str_off < cmdsize:
                raw = data[offset + str_off : offset + cmdsize]
                dylibs.append(raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace"))
        elif cmd == _LC_BUILD_VERSION and cmdsize >= 24:
            raw_minos = struct.unpack_from(f"{prefix}I", data, offset + 12)[0]
            minos = ((raw_minos >> 16) & 0xFFFF, (raw_minos >> 8) & 0xFF, raw_minos & 0xFF)
        elif cmd == _LC_VERSION_MIN_MACOSX and cmdsize >= 16 and minos is None:
            raw_ver = struct.unpack_from(f"{prefix}I", data, offset + 8)[0]
            minos = ((raw_ver >> 16) & 0xFFFF, (raw_ver >> 8) & 0xFF, raw_ver & 0xFF)
        offset += cmdsize

    return MachOInfo(cputype=cputype, dylibs=tuple(dylibs), minos=minos)


def parse_elf_64(data: bytes) -> ElfInfo:
    """Parse a 64-bit ELF binary into an :class:`ElfInfo`."""
    if len(data) < 64 or data[:4] != _ELF_MAGIC:
        raise ValueError("not an ELF binary")
    if data[4] != 2:
        raise ValueError(f"expected 64-bit ELF (class=2), got class={data[4]}")
    if data[5] == 1:
        endian = Endianness.LITTLE
    elif data[5] == 2:
        endian = Endianness.BIG
    else:
        raise ValueError(f"unknown ELF endianness {data[5]}")
    prefix = endian.value
    e_machine = struct.unpack_from(f"{prefix}H", data, 18)[0]
    e_phoff = struct.unpack_from(f"{prefix}Q", data, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from(f"{prefix}HH", data, 54)
    ph_types: list[int] = []
    has_needed = False
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        if off + 4 > len(data):
            raise ValueError("truncated ELF program header table")
        p_type = struct.unpack_from(f"{prefix}I", data, off)[0]
        ph_types.append(p_type)
        if p_type == _PT_DYNAMIC and off + 40 <= len(data):
            p_offset = struct.unpack_from(f"{prefix}Q", data, off + 8)[0]
            p_filesz = struct.unpack_from(f"{prefix}Q", data, off + 32)[0]
            end_dyn = min(len(data), p_offset + p_filesz)
            pos = p_offset
            while pos + 16 <= end_dyn:
                d_tag, _d_val = struct.unpack_from(f"{prefix}qQ", data, pos)
                if d_tag == _DT_NULL:
                    break
                if d_tag == _DT_NEEDED:
                    has_needed = True
                    break
                pos += 16
    is_static = _PT_INTERP not in ph_types and not has_needed
    return ElfInfo(machine=e_machine, is_static=is_static, ph_types=tuple(ph_types), has_needed=has_needed)


def parse_pe_64(data: bytes) -> PeInfo:
    """Parse a PE32+ binary into a :class:`PeInfo`."""
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError("not a PE binary (missing MZ header)")
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 26 > len(data) or data[pe_off : pe_off + 4] != b"PE\x00\x00":
        raise ValueError("not a PE binary (missing PE signature)")
    machine = struct.unpack_from("<H", data, pe_off + 4)[0]
    opt_magic = struct.unpack_from("<H", data, pe_off + 24)[0]
    return PeInfo(machine=machine, magic=opt_magic)


def _parse_minos_spec(spec: str) -> tuple[int, int]:
    parts = spec.strip().split(".")
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"invalid minos spec {spec!r}")
    return int(parts[0]), int(parts[1])


def verify_binary(path: Path, target: SlimTarget | str, *, minos: str = "11.0") -> list[str]:
    """Return a list of verification error messages (empty list means valid)."""
    parsed = target if isinstance(target, SlimTarget) else SlimTarget.parse(target)
    if parsed is None:
        return [f"unsupported target: {target}"]
    data = path.read_bytes()
    errors: list[str] = []
    if parsed in (SlimTarget.DARWIN_ARM64, SlimTarget.DARWIN_X64):
        try:
            info = parse_macho_64(data)
        except ValueError as exc:
            return [str(exc)]
        expected_cpu = _CPU_TYPE_ARM64 if parsed is SlimTarget.DARWIN_ARM64 else _CPU_TYPE_X86_64
        if info.cputype != expected_cpu:
            errors.append(f"unexpected Mach-O cputype 0x{info.cputype:08x} for {parsed.value}")
        expected_minos = _parse_minos_spec(minos)
        actual_minos = info.minos
        if actual_minos is None:
            errors.append(f"Mach-O has no LC_BUILD_VERSION/LC_VERSION_MIN_MACOSX (expected {minos})")
        elif actual_minos[:2] != expected_minos:
            errors.append(
                f"Mach-O minos is {actual_minos[0]}.{actual_minos[1]}.{actual_minos[2]}, expected {minos}"
            )
        for dylib in info.dylibs:
            if not dylib.startswith(_ALLOWED_MACOS_PREFIXES):
                errors.append(f"disallowed non-system Mach-O dylib: {dylib}")
        return errors

    if parsed in (SlimTarget.LINUX_X64, SlimTarget.LINUX_ARM64, SlimTarget.LINUX_X64_MUSL):
        try:
            info = parse_elf_64(data)
        except ValueError as exc:
            return [str(exc)]
        expected_machine = _EM_AARCH64 if parsed is SlimTarget.LINUX_ARM64 else _EM_X86_64
        if info.machine != expected_machine:
            errors.append(
                f"unexpected ELF machine {info.machine} for {parsed.value} (expected {expected_machine})"
            )
        if not info.is_static:
            errors.append("ELF binary is dynamically linked (PT_INTERP or DT_NEEDED present); expected static musl")
        return errors

    try:
        pe_info = parse_pe_64(data)
    except ValueError as exc:
        return [str(exc)]
    if pe_info.machine != _PE_MACHINE_AMD64:
        errors.append(f"unexpected PE machine 0x{pe_info.machine:04x} for win32-x64")
    if pe_info.magic != _PE_MAGIC_PE32PLUS:
        errors.append(f"unexpected PE optional magic 0x{pe_info.magic:04x} (expected PE32+)")
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    ap.add_argument(
        "--target",
        required=True,
        help="Slim target (darwin-arm64, darwin-x64, linux-x64, linux-arm64, win32-x64)",
    )
    ap.add_argument("--minos", default="11.0", help="Required macOS minos version (default: 11.0)")
    ap.add_argument("binary", type=Path, help="Path to binary to inspect")
    ns = ap.parse_args(argv)
    errors = verify_binary(ns.binary, ns.target, minos=ns.minos)
    if errors:
        for err in errors:
            print(f"binary_headers: {ns.binary}: {err}", file=sys.stderr)
        return 1
    print(f"binary_headers: {ns.binary} OK ({ns.target})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
