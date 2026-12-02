#!/usr/bin/env python3
"""Audit PE executables/DLLs/PYDs for Windows 8+/10+ APIs missing on Windows 7 SP1 (#188).

    python slim/win7_import_audit.py TREE [--fail]

Parses PE32 / PE32+ direct and delay-load import directories using Python stdlib only
(runs on Linux, macOS, and Windows).
"""

from __future__ import annotations

import argparse
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

PE_SUFFIXES = {".exe", ".dll", ".pyd"}

# Win8+ / Win10+ kernel/appmodel APIs observed as hard Windows 7 SP1 loader blockers (#188).
WIN7_FORBIDDEN_IMPORTS: frozenset[str] = frozenset({
    "GetSystemTimePreciseAsFileTime",
    "CreateFile2",
    "GetPackageFamilyName",
    "SetThreadDescription",
    "GetThreadDescription",
    "DiscardVirtualMemory",
    "PrefetchVirtualMemory",
    "WaitOnAddress",
    "WakeByAddressSingle",
    "WakeByAddressAll",
    "GetCurrentThreadStackLimits",
    "ResolveDelayLoadedAPI",
    "PathCchCanonicalizeEx",
    "PathCchCombineEx",
    "PathCchSkipRoot",
    "PathCchRemoveFileSpec",
})


@dataclass(frozen=True)
class ImportFinding:
    path: Path
    dll: str
    symbol: str
    delay_load: bool = False


def _read_cstr(data: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(data):
        return ""
    end = data.find(b"\x00", offset)
    if end == -1:
        end = len(data)
    return data[offset:end].decode("ascii", errors="replace")


def _rva_to_offset(rva: int, sections: list[tuple[int, int, int, int]]) -> int | None:
    for vaddr, vsize, raw_ptr, raw_size in sections:
        span = max(vsize, raw_size)
        if vaddr <= rva < vaddr + span:
            off = raw_ptr + (rva - vaddr)
            return off if off >= 0 else None
    return None


def _parse_thunk_table(
    data: bytes,
    thunk_rva: int,
    *,
    is_pe64: bool,
    sections: list[tuple[int, int, int, int]],
) -> list[str]:
    off = _rva_to_offset(thunk_rva, sections)
    if off is None:
        return []
    step = 8 if is_pe64 else 4
    fmt = "<Q" if is_pe64 else "<I"
    ord_flag = (1 << 63) if is_pe64 else (1 << 31)
    names: list[str] = []
    while off + step <= len(data):
        val = struct.unpack_from(fmt, data, off)[0]
        off += step
        if val == 0:
            break
        if val & ord_flag:
            continue
        hint_off = _rva_to_offset(int(val & 0x7FFFFFFF), sections)
        if hint_off is not None and hint_off + 2 < len(data):
            sym = _read_cstr(data, hint_off + 2)
            if sym:
                names.append(sym)
    return names


def parse_pe_imports(path: Path) -> list[tuple[str, str, bool]]:
    """Return list of `(dll, symbol, is_delay_load)` for a PE32 / PE32+ file."""
    data = path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        return []
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if pe + 24 > len(data) or data[pe : pe + 4] != b"PE\0\0":
        return []
    _machine, num_sections, _ts, _sym, _nsym, opt_size, _chars = struct.unpack_from("<HHIIIHH", data, pe + 4)
    opt = pe + 24
    if opt + opt_size > len(data) or opt_size < 112:
        return []
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic == 0x20B:
        is_pe64, dd_off = True, opt + 112
    elif magic == 0x10B:
        is_pe64, dd_off = False, opt + 96
    else:
        return []
    num_dd = struct.unpack_from("<I", data, dd_off - 4)[0]
    sec_off = opt + opt_size
    sections: list[tuple[int, int, int, int]] = []
    for i in range(num_sections):
        sh = sec_off + i * 40
        if sh + 40 > len(data):
            break
        vsize, vaddr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, sh + 8)
        sections.append((vaddr, vsize, raw_ptr, raw_size))

    imports: list[tuple[str, str, bool]] = []
    # Data directory entry 1: Direct Import Table
    if num_dd > 1 and dd_off + 16 <= opt + opt_size:
        imp_rva, _imp_size = struct.unpack_from("<II", data, dd_off + 8)
        if imp_rva:
            off = _rva_to_offset(imp_rva, sections)
            while off is not None and off + 20 <= len(data):
                oft, _ts, _fwd, name_rva, ft = struct.unpack_from("<IIIII", data, off)
                off += 20
                if not (oft or name_rva or ft):
                    break
                name_off = _rva_to_offset(name_rva, sections)
                dll = _read_cstr(data, name_off) if name_off is not None else ""
                for sym in _parse_thunk_table(data, oft or ft, is_pe64=is_pe64, sections=sections):
                    imports.append((dll, sym, False))
    # Data directory entry 13: Delay-Load Import Table
    if num_dd > 13 and dd_off + 14 * 8 <= opt + opt_size:
        delay_rva, _delay_size = struct.unpack_from("<II", data, dd_off + 13 * 8)
        if delay_rva:
            off = _rva_to_offset(delay_rva, sections)
            while off is not None and off + 32 <= len(data):
                _attrs, name_rva, _hmod, _iat, int_rva, _biat, _uiat, _ts = struct.unpack_from("<IIIIIIII", data, off)
                off += 32
                if not (name_rva or int_rva):
                    break
                name_off = _rva_to_offset(name_rva, sections)
                dll = _read_cstr(data, name_off) if name_off is not None else ""
                for sym in _parse_thunk_table(data, int_rva, is_pe64=is_pe64, sections=sections):
                    imports.append((dll, sym, True))
    return imports


def audit_tree(
    root: Path,
    *,
    forbidden: frozenset[str] = WIN7_FORBIDDEN_IMPORTS,
    include_delay_load: bool = False,
) -> list[ImportFinding]:
    findings: list[ImportFinding] = []
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() not in PE_SUFFIXES or not path.is_file():
            continue
        for dll, sym, is_delay in parse_pe_imports(path):
            if is_delay and not include_delay_load:
                continue
            if sym in forbidden:
                findings.append(ImportFinding(path=path, dll=dll, symbol=sym, delay_load=is_delay))
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, help="Staged Windows bundle or directory to scan")
    ap.add_argument("--fail", action="store_true", help="Exit 1 if any Win8+/Win10+ hard import is found")
    ap.add_argument("--include-delay-load", action="store_true")
    args = ap.parse_args(argv)
    findings = audit_tree(args.root, include_delay_load=args.include_delay_load)
    for f in findings:
        kind = "delay" if f.delay_load else "hard"
        rel = f.path.relative_to(args.root) if f.path.is_relative_to(args.root) else f.path
        print(f"WIN7-BLOCKER [{kind}] {rel}: {f.dll}!{f.symbol}")
    print(f"win7 import audit: {len(findings)} finding(s)")
    return 1 if args.fail and findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
