"""The Authenticode signing catalog survives the signing action's Resolve-Path.

azure/artifact-signing-action reads each line of unsigned.txt with Resolve-Path, which
treats [ ] * ? as wildcards. PortableGit ships usr\\bin\\[.exe, and its raw line failed
the release signing step ("The specified wildcard character pattern is not valid").
"""

import sys
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import build_bundle


class CatalogEntryTests(unittest.TestCase):
    def test_wildcard_characters_are_escaped(self):
        rel = PureWindowsPath(r"hermes-slim\pm-store\git\usr\bin\[.exe")
        self.assertEqual(build_bundle.catalog_entry(rel), r"hermes-slim\pm-store\git\usr\bin\`[.exe")
        self.assertEqual(build_bundle.catalog_entry(PureWindowsPath(r"a\[[.exe")), r"a\`[`[.exe")
        self.assertEqual(build_bundle.catalog_entry(PureWindowsPath(r"a\x]y.dll")), r"a\x`]y.dll")

    def test_ordinary_paths_are_unchanged(self):
        rel = PureWindowsPath(r"hermes-slim\python\Lib\site-packages\_cffi_backend.cp314-win_amd64.pyd")
        self.assertEqual(build_bundle.catalog_entry(rel), str(rel))

    def test_write_remaining_unsigned_list_escapes_and_filters_multiple_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            bundle = work / "hermes-slim"
            helper = work / "helper"
            signed_bin = bundle / "python" / "python.exe"
            bracket_bin = bundle / "pm-store" / "git" / "usr" / "bin" / "[.exe"
            helper_bin = helper / "zstd-win32-x64.exe"
            for path in (signed_bin, bracket_bin, helper_bin):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"MZ")

            def fake_scan(root: Path):
                if root == bundle:
                    return ([signed_bin], [bracket_bin])
                if root == helper:
                    return ([], [helper_bin])
                return ([], [])

            with patch("pe_signatures.scan", side_effect=fake_scan):
                remaining = build_bundle.write_remaining_unsigned_list(
                    [bundle, helper], work, "unsigned-retry.txt"
                )
            self.assertEqual(remaining, 2)
            lines = (work / "unsigned-retry.txt").read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                lines,
                [
                    r"hermes-slim\pm-store\git\usr\bin\`[.exe",
                    r"helper\zstd-win32-x64.exe",
                ],
            )

            with patch("pe_signatures.scan", return_value=([signed_bin], [])):
                self.assertEqual(
                    build_bundle.write_remaining_unsigned_list([bundle, helper], work, "unsigned-retry.txt"),
                    0,
                )
            self.assertEqual((work / "unsigned-retry.txt").read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
