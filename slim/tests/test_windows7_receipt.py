"""Only evidence from the required guest and exact test inputs passes."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

VERIFIER = Path(__file__).with_name("windows7_receipt.py")
GUEST = {"schema": 1, "os_version": "6.1.7601", "service_pack": 1, "architecture": "AMD64"}


class Windows7ReceiptTests(unittest.TestCase):
    def test_candidate_requires_both_original_hashes_and_the_installed_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive, setup = root / "Slim.zip", root / "Hermes-Setup.exe"
            archive.write_bytes(b"candidate")
            setup.write_bytes(b"installer")
            digest = hashlib.sha256(b"candidate").hexdigest()
            evidence = {
                "archive_sha256": digest,
                "installed_archive_sha256": digest,
                "setup_sha256": hashlib.sha256(b"installer").hexdigest(),
            }
            receipt = root / "receipt.json"
            receipt.write_text(json.dumps({**GUEST, "mode": "candidate", "evidence": evidence}))
            command = [sys.executable, str(VERIFIER), str(receipt), "candidate", str(archive), str(setup)]
            subprocess.run(command, check=True, capture_output=True, timeout=10)
            evidence["installed_archive_sha256"] = "0" * 64
            receipt.write_text(json.dumps({**GUEST, "mode": "candidate", "evidence": evidence}))
            rejected = subprocess.run(
                command, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            )
            self.assertEqual(rejected.returncode, 1)
            self.assertIn("evidence does not match", rejected.stderr)

    def test_fixture_requires_the_windows7_loader_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = root / "fixture.exe"
            fixture.write_bytes(b"fixture")
            evidence = {"fixture_sha256": hashlib.sha256(b"fixture").hexdigest(), "ntstatus": "0xC0000139"}
            receipt = root / "receipt.json"
            receipt.write_text(json.dumps({**GUEST, "mode": "loader-fixture", "evidence": evidence}))
            command = [sys.executable, str(VERIFIER), str(receipt), "loader-fixture", str(fixture)]
            subprocess.run(command, check=True, capture_output=True, timeout=10)
            for change in ({"os_version": "10.0.26100"}, {"evidence": {**evidence, "ntstatus": "0xC0000135"}}):
                receipt.write_text(json.dumps({**GUEST, "mode": "loader-fixture", "evidence": evidence, **change}))
                rejected = subprocess.run(command, check=False, capture_output=True, timeout=10)
                self.assertEqual(rejected.returncode, 1)
