#!/usr/bin/env python3
"""Audit PE executables/DLLs/PYDs for Windows 8+/10+ APIs missing on Windows 7 SP1 (#188).

    python slim/win7_import_audit.py TREE [--fail]

Parses PE32 / PE32+ direct and delay-load import directories using Python stdlib only
(runs on Linux, macOS, and Windows).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import struct
import sys
from collections.abc import Mapping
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
    "ProcessPrng",
})


@dataclass(frozen=True)
class ImportFinding:
    path: Path
    dll: str
    symbol: str
    delay_load: bool = False


@dataclass(frozen=True)
class AuditJsonFinding:
    path: str
    dll: str
    symbol: str
    delay_load: bool

    def to_json_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "dll": self.dll,
            "symbol": self.symbol,
            "delay_load": self.delay_load,
        }


@dataclass(frozen=True)
class AuditJsonReport:
    total_findings: int
    unexpected_findings: int
    allowlisted_findings: int
    binaries_with_findings: int
    unexpected: tuple[AuditJsonFinding, ...]
    by_binary: dict[str, list[str]]

    def to_json_dict(self) -> dict[str, object]:
        return {
            "total_findings": self.total_findings,
            "unexpected_findings": self.unexpected_findings,
            "allowlisted_findings": self.allowlisted_findings,
            "binaries_with_findings": self.binaries_with_findings,
            "unexpected": [item.to_json_dict() for item in self.unexpected],
            "by_binary": self.by_binary,
        }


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


def _has_clean_bundled_shim(
    pe_path: Path,
    dll_name: str,
    *,
    forbidden: frozenset[str],
    shim_cache: dict[Path, bool],
) -> bool:
    """True when *dll_name* is shipped alongside *pe_path* (e.g. CPython's
    ``api-ms-win-core-path-l1-1-0.dll`` next to ``python314.dll``) and the shim
    itself carries no forbidden hard imports."""
    target_lower = dll_name.lower()
    if not target_lower.endswith(".dll"):
        return False
    sibling = next(
        (p for p in pe_path.parent.iterdir() if p.is_file() and p.name.lower() == target_lower),
        None,
    )
    if sibling is None or sibling == pe_path:
        return False
    if sibling not in shim_cache:
        shim_cache[sibling] = not any(
            not is_delay and sym in forbidden for _d, sym, is_delay in parse_pe_imports(sibling)
        )
    return shim_cache[sibling]


def audit_tree(
    root: Path,
    *,
    forbidden: frozenset[str] = WIN7_FORBIDDEN_IMPORTS,
    include_delay_load: bool = False,
    respect_bundled_shims: bool = True,
) -> list[ImportFinding]:
    findings: list[ImportFinding] = []
    shim_cache: dict[Path, bool] = {}
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() not in PE_SUFFIXES or not path.is_file():
            continue
        for dll, sym, is_delay in parse_pe_imports(path):
            if is_delay and not include_delay_load:
                continue
            if sym not in forbidden:
                continue
            if respect_bundled_shims and _has_clean_bundled_shim(
                path, dll, forbidden=forbidden, shim_cache=shim_cache
            ):
                continue
            findings.append(ImportFinding(path=path, dll=dll, symbol=sym, delay_load=is_delay))
    return findings


def load_allowlist(path: Path) -> list[str]:
    """Load relative POSIX path glob patterns for tracked non-core Win7 blockers."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, Mapping):
        patterns = raw.get("allowed_patterns", [])
    elif isinstance(raw, list):
        patterns = raw
    else:
        raise ValueError(f"invalid allowlist format in {path}")
    return [str(p) for p in (patterns if isinstance(patterns, list) else ())]


def partition_findings(
    root: Path,
    findings: list[ImportFinding],
    allowlist_patterns: list[str] | None = None,
) -> tuple[list[ImportFinding], list[ImportFinding]]:
    """Split *findings* into ``(unexpected, allowlisted)`` using POSIX glob patterns."""
    if not allowlist_patterns:
        return list(findings), []
    unexpected: list[ImportFinding] = []
    allowlisted: list[ImportFinding] = []
    for finding in findings:
        rel = (
            finding.path.relative_to(root).as_posix()
            if finding.path.is_relative_to(root)
            else finding.path.as_posix()
        )
        if any(fnmatch.fnmatch(rel, pat) for pat in allowlist_patterns):
            allowlisted.append(finding)
        else:
            unexpected.append(finding)
    return unexpected, allowlisted


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, help="Staged Windows bundle or directory to scan")
    ap.add_argument("--fail", action="store_true", help="Exit 1 if any unexpected Win8+/Win10+ hard import is found")
    ap.add_argument("--include-delay-load", action="store_true")
    ap.add_argument("--no-bundled-shims", action="store_true", help="Do not ignore imports satisfied by clean sibling DLL shims")
    ap.add_argument("--allowlist", type=Path, default=None, help="JSON file listing tracked optional-tool path globs")
    ap.add_argument("--json", type=Path, default=None, help="Write structured audit report JSON to this path")
    args = ap.parse_args(argv)
    findings = audit_tree(
        args.root,
        include_delay_load=args.include_delay_load,
        respect_bundled_shims=not args.no_bundled_shims,
    )
    patterns = load_allowlist(args.allowlist) if args.allowlist else None
    unexpected, allowlisted = partition_findings(args.root, findings, patterns)
    for f in unexpected:
        kind = "delay" if f.delay_load else "hard"
        rel = f.path.relative_to(args.root).as_posix() if f.path.is_relative_to(args.root) else str(f.path)
        print(f"WIN7-BLOCKER [{kind}] {rel}: {f.dll}!{f.symbol}")
    for f in allowlisted:
        kind = "delay" if f.delay_load else "hard"
        rel = f.path.relative_to(args.root).as_posix() if f.path.is_relative_to(args.root) else str(f.path)
        print(f"WIN7-TRACKED [{kind}] {rel}: {f.dll}!{f.symbol}")
    if args.json is not None:
        by_binary: dict[str, list[str]] = {}
        for f in findings:
            rel = f.path.relative_to(args.root).as_posix() if f.path.is_relative_to(args.root) else str(f.path)
            by_binary.setdefault(rel, []).append(f"{f.dll}!{f.symbol}")
        report = AuditJsonReport(
            total_findings=len(findings),
            unexpected_findings=len(unexpected),
            allowlisted_findings=len(allowlisted),
            binaries_with_findings=len(by_binary),
            unexpected=tuple(
                AuditJsonFinding(
                    path=f.path.relative_to(args.root).as_posix() if f.path.is_relative_to(args.root) else str(f.path),
                    dll=f.dll,
                    symbol=f.symbol,
                    delay_load=f.delay_load,
                )
                for f in unexpected
            ),
            by_binary=by_binary,
        )
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report.to_json_dict(), indent=2) + "\n", encoding="utf-8")
    print(
        f"win7 import audit: {len(findings)} total finding(s) "
        f"({len(unexpected)} unexpected, {len(allowlisted)} tracked)"
    )
    return 1 if args.fail and unexpected else 0


if __name__ == "__main__":
    raise SystemExit(main())
