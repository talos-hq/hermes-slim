"""Behaviour tests for prooft + soldr attestations (`slim/attest.py`) and `./push` (`slim/push.py`).

    python -m unittest slim/tests/test_attest_push.py -v
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from slim import attest, push


class SoldrPorcelainTests(unittest.TestCase):
    def test_accepts_passing_fmt_and_clippy_summary(self):
        summary = json.dumps({
            "command": "soldr lint",
            "exit_code": 0,
            "status": "ok",
            "steps": [
                {"name": "fmt", "ok": True, "exit_code": 0},
                {"name": "clippy", "ok": True, "exit_code": 0},
            ],
        })
        self.assertIsNone(attest.parse_soldr_porcelain(f"noise\n{summary}\n", ("fmt", "clippy")))
        compact = json.dumps({"duration_ms": 1200, "exit_code": 0, "schema_version": 2, "status": "ok"})
        self.assertIsNone(attest.parse_soldr_porcelain(compact, ("fmt", "clippy")))

    def test_rejects_failed_or_missing_step(self):
        missing_clippy = json.dumps({
            "command": "soldr lint",
            "exit_code": 0,
            "status": "ok",
            "steps": [{"name": "fmt", "ok": True, "exit_code": 0}],
        })
        self.assertIn("clippy", attest.parse_soldr_porcelain(missing_clippy, ("fmt", "clippy")) or "")

        failed = json.dumps({
            "command": "soldr lint",
            "exit_code": 1,
            "status": "failed",
            "steps": [{"name": "fmt", "ok": True}, {"name": "clippy", "ok": False}],
        })
        self.assertIn("exit_code=1", attest.parse_soldr_porcelain(failed, ("fmt", "clippy")) or "")
        self.assertIn("no porcelain JSON", attest.parse_soldr_porcelain("plain text only", ("fmt",)) or "")


class PushPlanTests(unittest.TestCase):
    def test_refusal_blocks_protected_detached_and_dirty(self):
        self.assertIsNotNone(push.refusal("main", False))
        self.assertIsNotNone(push.refusal("master", False))
        self.assertIsNotNone(push.refusal("HEAD", False))
        self.assertIsNotNone(push.refusal("feat/x", True))
        self.assertIsNone(push.refusal("feat/x", False))

    def test_plan_orders_fetch_rebase_attest_push_pr(self):
        steps = push.plan("feat/x", python="/py", repo="talos-hq/hermes-slim")
        self.assertEqual([s.name for s in steps], ["fetch", "rebase", "attest", "push", "pr"])
        self.assertEqual(steps[0].argv, ("git", "fetch", "origin", "main"))
        self.assertEqual(steps[1].argv, ("git", "rebase", "origin/main"))
        self.assertEqual(steps[2].argv, ("/py", "-m", "slim.attest"))
        self.assertIn("--force-with-lease", steps[3].argv)
        self.assertEqual(steps[4].argv[:3], ("gh", "pr", "create"))
        self.assertEqual(steps[4].argv[-2:], ("-R", "talos-hq/hermes-slim"))
        self.assertEqual(push.origin_repo_slug("https://github.com/talos-hq/hermes-slim.git"), "talos-hq/hermes-slim")
        self.assertEqual(push.origin_repo_slug("git@github.com:talos-hq/hermes-slim.git"), "talos-hq/hermes-slim")

    def test_policy_parses_with_prooft_when_installed(self):
        prooft = shutil.which("prooft")
        if not prooft:
            self.skipTest("prooft CLI not installed")
        res = subprocess.run(
            [prooft, "-C", str(REPO), "lanes"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        for lane in attest.lanes():
            self.assertIn(lane, res.stdout)


if __name__ == "__main__":
    unittest.main()
