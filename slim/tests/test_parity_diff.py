"""RED->GREEN unit tests for the cross-vs-native bundle parity differ (#131)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _populate_bundle(root: Path, files: dict[str, bytes]) -> Path:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return root


class ParityDiffTests(unittest.TestCase):
    def _base_files(self) -> dict[str, bytes]:
        return {
            "hermes-slim/BUNDLE.json": b'{"target":"darwin-arm64","commit":"abc123"}',
            "hermes-slim/app/run_agent.py": b"print('hi')\n",
            "hermes-slim/python/lib/python3.14/site-packages/nemo_relay/__init__.py": b"VERSION = '1.0'\n",
            "hermes-slim/python/lib/python3.14/site-packages/nemo_relay-1.0.dist-info/METADATA": b"Name: nemo-relay\n",
            "hermes-slim/python/lib/python3.14/site-packages/nemo_relay-1.0.dist-info/RECORD": b"nemo_relay/__init__.py,,\n",
            "hermes-slim/python/lib/python3.14/site-packages/pydantic_core/_pydantic_core.so": b"\xcf\xfa\xed\xfe",
        }

    def test_flags_planted_missing_package_like_nemo_relay(self):
        import parity_diff

        with tempfile.TemporaryDirectory() as td:
            native = _populate_bundle(Path(td) / "native", self._base_files())
            cross_files = {
                k: v for k, v in self._base_files().items() if "nemo_relay" not in k
            }
            cross = _populate_bundle(Path(td) / "cross", cross_files)

            report = parity_diff.diff_trees(native, cross)
            self.assertFalse(report.ok, "expected parity differ to fail on missing nemo-relay package")
            self.assertTrue(
                any("nemo_relay" in p for p in report.missing_in_cross),
                f"expected nemo_relay in missing_in_cross, got {report}",
            )

    def test_passes_on_explicitly_allowlisted_cross_vs_native_differences(self):
        import parity_diff

        with tempfile.TemporaryDirectory() as td:
            native_files = dict(self._base_files())
            native_files["hermes-slim/pm-store/facts.json"] = b"{}"
            native_files["hermes-slim/pm-store/node-22/bin/node"] = b"ELF"
            native_files["hermes-slim/python/bin/httpx"] = b"#!/usr/bin/env python3\n"
            native_files["hermes-slim/app/__pycache__/run_agent.cpython-314.pyc"] = b"NATIVE_PYC"

            cross_files = dict(self._base_files())
            cross_files["hermes-slim/BUNDLE.json"] = b'{"target":"darwin-arm64","commit":"def456"}'
            cross_files["hermes-slim/app/__pycache__/run_agent.cpython-314.pyc"] = b"CROSS_PYC_DIFFERENT_TIMESTAMP"
            cross_files["hermes-slim/python/lib/python3.14/site-packages/nemo_relay-1.0.dist-info/RECORD"] = (
                b"nemo_relay/__init__.py,sha256=abc,12\n"
            )

            native = _populate_bundle(Path(td) / "native", native_files)
            cross = _populate_bundle(Path(td) / "cross", cross_files)

            report = parity_diff.diff_trees(native, cross)
            self.assertTrue(report.ok, f"expected allowlisted diffs to pass, got {report.format()}")
            self.assertGreater(len(report.allowlisted), 0)

    def test_flags_content_mismatch_on_non_allowlisted_binary(self):
        import parity_diff

        with tempfile.TemporaryDirectory() as td:
            native = _populate_bundle(Path(td) / "native", self._base_files())
            cross_files = dict(self._base_files())
            cross_files["hermes-slim/python/lib/python3.14/site-packages/pydantic_core/_pydantic_core.so"] = b"\x00\x00\x00\x00"
            cross = _populate_bundle(Path(td) / "cross", cross_files)

            report = parity_diff.diff_trees(native, cross)
            self.assertFalse(report.ok)
            self.assertTrue(any("_pydantic_core.so" in p for p in report.content_mismatches))

    def test_ci_legs_report_names_not_acquired_verify_cancels_as_verify_misses(self):
        import ci_legs

        jobs = [
            ci_legs.JobRecord.from_github_json({
                "name": "verify (darwin-arm64, macos-26)",
                "conclusion": "cancelled",
                "runner_name": None,
                "steps": [],
            })
        ]
        report = ci_legs.classify(jobs, {"verify (darwin-arm64, macos-26)": ["The job was not acquired by Runner"]})
        self.assertEqual(report.not_acquired, ("verify (darwin-arm64, macos-26)",))
        lines = ci_legs.format_report(report)
        self.assertTrue(any("VERIFY MISS" in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
