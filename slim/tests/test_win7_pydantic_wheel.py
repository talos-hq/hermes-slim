"""Repacking a rebuilt extension preserves the locked wheel's metadata."""

import csv
import hashlib
import io
import sys
import tempfile
import unittest
from base64 import urlsafe_b64decode
from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_win7_pydantic import replace_extension
from build_win7_wheels import WHEEL_SPECS, assert_win7_clean_pe, locked_wheel_filename
from test_win7_import_audit import _make_pe64_with_imports


class Win7PydanticWheelTests(unittest.TestCase):
    def test_repacked_wheel_records_the_rebuilt_extension(self):
        native = "pydantic_core/_pydantic_core.cp314-win_amd64.pyd"
        metadata = "pydantic_core-2.50.1.dist-info/WHEEL"
        record = "pydantic_core-2.50.1.dist-info/RECORD"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original, output = root / "upstream.whl", root / "rebuilt.whl"
            extension = root / "_pydantic_core.dll"
            extension.write_bytes(b"rebuilt DLL")
            with ZipFile(original, "w") as wheel:
                wheel.writestr(native, b"upstream DLL")
                wheel.writestr(metadata, "Tag: cp314-cp314-win_amd64\n")
                wheel.writestr(record, f"{native},sha256=old,12\n{metadata},sha256=kept,27\n{record},,\n")

            replace_extension(original, extension, output)

            with ZipFile(output) as wheel:
                self.assertEqual(wheel.read(native), extension.read_bytes())
                self.assertEqual(wheel.read(metadata), b"Tag: cp314-cp314-win_amd64\n")
                rows = {name: (digest, size) for name, digest, size in csv.reader(io.StringIO(wheel.read(record).decode()))}
                digest, size = rows[native]
                self.assertEqual(size, str(extension.stat().st_size))
                self.assertEqual(urlsafe_b64decode(digest.removeprefix("sha256=") + "="), hashlib.sha256(wheel.read(native)).digest())
                self.assertEqual(rows[metadata], ("sha256=kept", "27"))
                self.assertEqual(rows[record], ("", ""))

    def test_repacked_abi3_wheel_and_clean_pe_gate(self):
        native = "watchfiles/_rust_notify.pyd"
        record = "watchfiles-1.3.0.dist-info/RECORD"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original, output = root / "watchfiles.whl", root / "rebuilt.whl"
            clean_dll = root / "_rust_notify.dll"
            clean_dll.write_bytes(_make_pe64_with_imports({"KERNEL32.dll": ["GetSystemTimeAsFileTime"]}))
            assert_win7_clean_pe(clean_dll)

            bad_dll = root / "bad.dll"
            bad_dll.write_bytes(_make_pe64_with_imports({"bcryptprimitives.dll": ["ProcessPrng"]}))
            with self.assertRaisesRegex(RuntimeError, "ProcessPrng"):
                assert_win7_clean_pe(bad_dll)

            with ZipFile(original, "w") as wheel:
                wheel.writestr(native, b"old")
                wheel.writestr(record, f"{native},sha256=old,3\n{record},,\n")

            replace_extension(original, clean_dll, output, pyd_prefix="watchfiles/_rust_notify")
            with ZipFile(output) as wheel:
                self.assertEqual(wheel.read(native), clean_dll.read_bytes())

    def test_all_declared_wheel_specs_exist_in_uv_lock(self):
        import tomllib

        repo_root = Path(__file__).resolve().parents[2]
        lock_data = tomllib.loads((repo_root / "uv.lock").read_text(encoding="utf-8"))
        for spec in WHEEL_SPECS.values():
            filename = locked_wheel_filename(spec, lock_data)
            self.assertTrue(filename.endswith(spec.wheel_tag), f"{spec.package}: {filename}")
