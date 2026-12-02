"""Regression test for #135: CI's downloaded wheels/ directory must never leak into bundle/app/.

    python -m unittest slim/tests/test_bundle_app_exclude.py -v
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO / "slim"))
import build_bundle


def _stage_app(repo: Path, app: Path) -> None:
    if hasattr(build_bundle, "stage_app_sources"):
        build_bundle.stage_app_sources(repo, app)
        return
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo, capture_output=True, check=True, timeout=60,
    ).stdout
    for rel in tracked.decode().split("\0"):
        if not rel or rel.split("/", 1)[0] in build_bundle.APP_EXCLUDE:
            continue
        src = repo / rel
        if src.is_file():
            (app / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, app / rel, follow_symlinks=False)


class WheelsExcludeTests(unittest.TestCase):
    def test_untracked_wheels_dir_is_not_copied_into_app(self):
        with tempfile.TemporaryDirectory(prefix="hs-wheels-exclude-") as td:
            root = Path(td)
            repo = root / "repo"
            app = root / "app"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=30)
            (repo / "hermes").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            subprocess.run(["git", "add", "hermes"], cwd=repo, check=True, timeout=30)
            (repo / "wheels").mkdir()
            (repo / "wheels" / "x.whl").write_bytes(b"fake-wheel-bytes")

            _stage_app(repo, app)

            self.assertTrue((app / "hermes").is_file())
            self.assertFalse(
                (app / "wheels" / "x.whl").exists(),
                "untracked wheels/ leaked into bundle/app/ (#135)",
            )
            self.assertFalse((app / "wheels").exists())


if __name__ == "__main__":
    unittest.main()
