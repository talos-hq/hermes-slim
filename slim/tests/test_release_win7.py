"""Stable publication requires exact, passing Windows 7 guest evidence."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from slim.release_manifest import entries
from slim.release_win7 import sha256, stage_accepted_candidate, stage_files, trusted_source

TAG = "v0.2.2"
REPO = "talos-hq/hermes-slim"
COMMIT = "a" * 40


class Win7ReleaseTests(unittest.TestCase):
    def test_only_the_guest_accepted_bytes_are_staged_as_the_win7_asset(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            signed, dist = root / "signed", root / "dist"
            signed.mkdir()
            dist.mkdir()
            archive = signed / "hermes-slim-aaaaaaaa-win32-x64-win7-candidate.zip"
            with ZipFile(archive, "w") as bundle:
                bundle.writestr("hermes-slim/BUNDLE.json", json.dumps({"version": TAG}))
            setup = signed / "Hermes-Setup.exe"
            setup.write_bytes(b"signed installer fixture")
            receipt = root / "receipt.json"
            receipt.write_text(json.dumps({
                "schema": 1, "os_version": "6.1.7601", "service_pack": 1, "architecture": "AMD64", "mode": "candidate",
                "evidence": {
                    "archive_sha256": sha256(archive), "installed_archive_sha256": sha256(archive), "setup_sha256": sha256(setup),
                },
            }))

            with self.assertRaisesRegex(ValueError, "candidate version does not match"):
                stage_files(signed, receipt, dist, "v0.2.3")
            self.assertEqual(list(dist.iterdir()), [])
            unexpected = root / "unexpected"
            unexpected.mkdir()
            setup.write_bytes(b"different installer")
            with self.assertRaisesRegex(ValueError, "evidence does not match"):
                stage_files(signed, receipt, unexpected, TAG)
            self.assertEqual(list(unexpected.iterdir()), [])
            setup.write_bytes(b"signed installer fixture")
            stage_files(signed, receipt, dist, TAG)
            self.assertEqual((dist / archive.name).read_bytes(), archive.read_bytes())
            self.assertEqual((dist / setup.name).read_bytes(), setup.read_bytes())
            self.assertEqual(entries(dist), [("bundle", "win32-x64-win7-candidate", archive.name, sha256(archive), archive.stat().st_size)])

    def test_failing_or_wrong_commit_evidence_cannot_authorize_publication(self):
        source = {
            "head_repository": {"full_name": REPO}, "head_branch": "main", "path": ".github/workflows/slim-bundle.yml",
            "event": "workflow_dispatch", "conclusion": "success", "head_sha": COMMIT,
        }
        self.assertTrue(trusted_source(source, REPO, "main", COMMIT))
        self.assertFalse(trusted_source({**source, "head_sha": "b" * 40}, REPO, "main", COMMIT))
        with tempfile.TemporaryDirectory() as temp, patch("slim.release_win7.github", return_value=[]):
            dist = Path(temp)
            with self.assertRaisesRegex(SystemExit, "stable publication is blocked"):
                stage_accepted_candidate(REPO, "main", COMMIT, dist, TAG)
            self.assertEqual(list(dist.iterdir()), [])
