"""RED->GREEN unit tests for the Windows 7 SP1 PE import auditor (#188)."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _make_pe64_with_imports(imports: dict[str, list[str]]) -> bytes:
    """Build a minimal valid PE32+ binary whose import directory maps DLL -> function names."""
    # Layout:
    # 0x000..0x07F: DOS header (e_lfanew = 0x80)
    # 0x080..0x187: PE sig (4) + COFF (20) + Optional PE32+ (240)
    # 0x188..0x1AF: 1 section header (.rdata at RVA 0x1000, raw offset 0x200, size 0x1000)
    # 0x200..0x11FF: .rdata holding IMAGE_IMPORT_DESCRIPTORs, ILTs, DLL names, Hint/Name entries
    sec_rva = 0x1000
    sec_raw = 0x200
    rdata = bytearray(0x1000)

    n_dlls = len(imports)
    cursor = (n_dlls + 1) * 20  # reserve space for IMAGE_IMPORT_DESCRIPTOR array + null terminator

    def _put_bytes(payload: bytes) -> int:
        nonlocal cursor
        if cursor % 2:
            cursor += 1
        rva = sec_rva + cursor
        rdata[cursor : cursor + len(payload)] = payload
        cursor += len(payload)
        return rva

    desc_offset = 0
    for dll_name, funcs in imports.items():
        dll_rva = _put_bytes(dll_name.encode("ascii") + b"\x00")
        hint_rvas = [_put_bytes(b"\x00\x00" + fn.encode("ascii") + b"\x00") for fn in funcs]
        # 64-bit ILT array terminated by 0
        if cursor % 8:
            cursor += 8 - (cursor % 8)
        ilt_rva = sec_rva + cursor
        for hrva in hint_rvas:
            struct.pack_into("<Q", rdata, cursor, hrva)
            cursor += 8
        cursor += 8  # null terminator
        # IMAGE_IMPORT_DESCRIPTOR: OriginalFirstThunk, TimeDateStamp, ForwarderChain, Name, FirstThunk
        struct.pack_into("<IIIII", rdata, desc_offset, ilt_rva, 0, 0, dll_rva, ilt_rva)
        desc_offset += 20

    buf = bytearray(sec_raw + len(rdata))
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\0\0"
    # COFF header: Machine=AMD64, NumberOfSections=1, SizeOfOptionalHeader=240
    struct.pack_into("<HHIIIHH", buf, 0x84, 0x8664, 1, 0, 0, 0, 240, 0x22)
    opt = 0x98
    struct.pack_into("<H", buf, opt, 0x20B)  # PE32+
    struct.pack_into("<I", buf, opt + 108, 16)  # NumberOfRvaAndSizes
    # Import Directory is entry 1 (offset opt + 112 + 8)
    struct.pack_into("<II", buf, opt + 112 + 8, sec_rva, (n_dlls + 1) * 20)
    # Section header at 0x98 + 240 = 0x188
    sh = opt + 240
    buf[sh : sh + 8] = b".rdata\x00\x00"
    struct.pack_into("<IIIIIIHHI", buf, sh + 8, len(rdata), sec_rva, len(rdata), sec_raw, 0, 0, 0, 0, 0x40000040)
    buf[sec_raw : sec_raw + len(rdata)] = rdata
    return bytes(buf)


class Win7ImportAuditTests(unittest.TestCase):
    def test_flags_win8_plus_hard_imports_and_passes_clean_win7_binary(self):
        import win7_import_audit as audit

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bad = root / "python314.dll"
            bad.write_bytes(_make_pe64_with_imports({"KERNEL32.dll": ["GetSystemTimePreciseAsFileTime", "CreateFileW"]}))
            good = root / "clean.pyd"
            good.write_bytes(_make_pe64_with_imports({"KERNEL32.dll": ["GetSystemTimeAsFileTime", "GetProcAddress"]}))

            findings = audit.audit_tree(root)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].path.name, "python314.dll")
            self.assertEqual(findings[0].symbol, "GetSystemTimePreciseAsFileTime")

            bad.unlink()
            self.assertEqual(audit.audit_tree(root), [])

    def test_flags_createfile2_and_getpackagefamilyname(self):
        import win7_import_audit as audit

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "computer-use.exe").write_bytes(
                _make_pe64_with_imports({"KERNEL32.dll": ["CreateFile2", "GetPackageFamilyName"]})
            )
            findings = audit.audit_tree(root)
            self.assertEqual({f.symbol for f in findings}, {"CreateFile2", "GetPackageFamilyName"})

    def test_bundled_clean_shim_suppresses_false_positive_but_unclean_shim_fails(self):
        import win7_import_audit as audit

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "python"
            root.mkdir()
            (root / "python314.dll").write_bytes(
                _make_pe64_with_imports({"api-ms-win-core-path-l1-1-0.dll": ["PathCchCombineEx", "PathCchSkipRoot"]})
            )
            # Without sibling shim, PathCch* is flagged.
            self.assertEqual(len(audit.audit_tree(root)), 2)

            # With clean sibling shim DLL (like CPython's bundled Win7 shim), 0 findings.
            shim = root / "api-ms-win-core-path-l1-1-0.dll"
            shim.write_bytes(_make_pe64_with_imports({"KERNEL32.dll": ["GetProcAddress"]}))
            self.assertEqual(audit.audit_tree(root), [])

            # If the shim itself hard-imports a Win8+ API, both shim and caller are flagged.
            shim.write_bytes(_make_pe64_with_imports({"KERNEL32.dll": ["GetSystemTimePreciseAsFileTime"]}))
            flagged_names = {f.path.name for f in audit.audit_tree(root)}
            self.assertEqual(flagged_names, {"python314.dll", "api-ms-win-core-path-l1-1-0.dll"})

    def test_allowlist_and_json_gate_fail_on_core_and_rebuilt_wheel_regression(self):
        import json
        import win7_import_audit as audit

        allowlist = Path(__file__).resolve().parents[1] / "win7_audit_allowlist.json"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            report = root / "audit.json"
            rg = root / "pm-store" / "ripgrep-15.2.0-win32-x64" / "rg.exe"
            rg.parent.mkdir(parents=True)
            rg.write_bytes(_make_pe64_with_imports({"bcryptprimitives.dll": ["ProcessPrng"]}))

            # Only allowlisted external tool present -> gate passes (exit 0) and records tracked finding.
            rc = audit.main([str(root), "--allowlist", str(allowlist), "--json", str(report), "--fail"])
            self.assertEqual(rc, 0)
            data = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(data["unexpected_findings"], 0)
            self.assertEqual(data["allowlisted_findings"], 1)

            # Rebuilt Rust PyO3 wheel (e.g. primp) is NO LONGER allowlisted -> regression MUST fail!
            primp = root / "python" / "Lib" / "site-packages" / "primp" / "primp.pyd"
            primp.parent.mkdir(parents=True)
            primp.write_bytes(_make_pe64_with_imports({"KERNEL32.dll": ["GetSystemTimePreciseAsFileTime"]}))
            rc_wheel = audit.main([str(root), "--allowlist", str(allowlist), "--json", str(report), "--fail"])
            self.assertEqual(rc_wheel, 1)
            data_wheel = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(data_wheel["unexpected_findings"], 1)
            self.assertEqual(data_wheel["unexpected"][0]["path"], "python/Lib/site-packages/primp/primp.pyd")
            primp.unlink()

            # Introduce a core regression in python314.dll -> gate MUST fail (exit 1).
            core_dll = root / "python" / "python314.dll"
            core_dll.parent.mkdir(parents=True, exist_ok=True)
            core_dll.write_bytes(_make_pe64_with_imports({"KERNEL32.dll": ["GetSystemTimePreciseAsFileTime"]}))
            rc_fail = audit.main([str(root), "--allowlist", str(allowlist), "--json", str(report), "--fail"])
            self.assertEqual(rc_fail, 1)
            data_fail = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(data_fail["unexpected_findings"], 1)
            self.assertEqual(data_fail["unexpected"][0]["path"], "python/python314.dll")


if __name__ == "__main__":
    unittest.main()
