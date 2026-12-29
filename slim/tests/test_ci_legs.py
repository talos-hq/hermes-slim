"""Behaviour of slim/ci_legs.py: bundle-leg selection and runner-acquisition classification.

    python -m unittest discover -s slim/tests
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import build_bundle
import ci_legs as c

NOT_ACQUIRED = "The job was not acquired by Runner of type hosted even after multiple attempts"


def job(name, conclusion, runner="", steps=0):
    return {"name": name, "conclusion": conclusion, "runner_name": runner,
            "steps": [{}] * steps}


class LegTests(unittest.TestCase):
    def targets(self, legs):
        return {leg["target"]: leg["os"] for leg in legs}

    def test_push_builds_every_leg_on_the_pinned_arm_image(self):
        legs, skipped = c.select_legs("push", [], "")
        # Every target build_bundle.py can build ships from a release: each needs a leg.
        self.assertEqual(set(self.targets(legs)), set(build_bundle.TARGETS))
        self.assertEqual(self.targets(legs)["darwin-arm64"], c.DEFAULT_ARM_IMAGE)
        self.assertNotEqual(c.DEFAULT_ARM_IMAGE, "macos-latest")
        self.assertEqual(skipped, [])

    def test_pr_skips_arm_and_says_so(self):
        legs, skipped = c.select_legs("pull_request", [], "")
        self.assertNotIn("darwin-arm64", self.targets(legs))
        self.assertEqual([s["target"] for s in skipped], ["darwin-arm64"])
        self.assertIn("ci:bundle-macos", skipped[0]["reason"])

    def test_label_or_dispatch_image_opts_back_in(self):
        legs, _ = c.select_legs("pull_request", ["ci:bundle-macos"], "")
        self.assertIn("darwin-arm64", self.targets(legs))
        legs, _ = c.select_legs("workflow_dispatch", [], "macos-26")
        self.assertEqual(self.targets(legs)["darwin-arm64"], "macos-26")

    def test_dell_linux_runner_selection_for_same_repo_runs(self):
        hosted, _ = c.select_legs("pull_request", [], "", use_dell_linux=False)
        self.assertEqual(self.targets(hosted)["linux-x64"], "ubuntu-latest")
        dell, _ = c.select_legs("pull_request", [], "", use_dell_linux=True)
        self.assertEqual(self.targets(dell)["linux-x64"], c.DELL_LINUX_X64_RUNNER)


class ClassifyTests(unittest.TestCase):
    def test_zero_step_not_acquired_cancel_is_capacity_not_failure(self):
        jobs = [job("bundle (darwin-arm64, macos-15)", "cancelled"),
                job("bundle (linux-x64, ubuntu-latest)", "success", "GitHub Actions 1", 16)]
        report = c.classify(jobs, {"bundle (darwin-arm64, macos-15)": [NOT_ACQUIRED]})
        self.assertEqual(report["not_acquired"], ["bundle (darwin-arm64, macos-15)"])
        self.assertEqual(report["failed"], [])

    def test_real_failure_and_cancel_after_steps_still_fail(self):
        jobs = [job("bundle (win32-x64, windows-latest)", "failure", "GitHub Actions 2", 9),
                job("bundle (darwin-x64, macos-15-intel)", "cancelled", "GitHub Actions 3", 4)]
        report = c.classify(jobs, {})
        self.assertEqual(sorted(report["failed"]), sorted(j["name"] for j in jobs))
        self.assertEqual(report["not_acquired"], [])

    def test_zero_step_cancel_without_the_annotation_is_not_excused(self):
        report = c.classify([job("bundle (darwin-arm64, macos-15)", "cancelled")],
                            {"bundle (darwin-arm64, macos-15)": ["Canceling since a higher priority waiting request exists"]})
        self.assertEqual(report["not_acquired"], [])
        self.assertEqual(report["superseded"], ["bundle (darwin-arm64, macos-15)"])

    def test_audit_not_acquired_cancel_is_capacity_miss_not_failure(self):
        jobs = [
            job("audit (macos-arm64)", "cancelled"),
            job("audit (windows-x64)", "success", "GitHub Actions 1", 6),
        ]
        report = c.classify(
            jobs,
            {"audit (macos-arm64)": [NOT_ACQUIRED]},
            check_step_failures=True,
        )
        self.assertEqual(report["not_acquired"], ["audit (macos-arm64)"])
        self.assertEqual(report["failed"], [])

    def test_audit_continue_on_error_step_failure_still_fails_when_checked(self):
        failed_step_job = {
            "name": "audit (macos-arm64)",
            "conclusion": "success",
            "runner_name": "GitHub Actions 9",
            "steps": [
                {"name": "Checkout", "conclusion": "success"},
                {"name": "Install and audit", "conclusion": "failure"},
            ],
        }
        # Default (bundle-report) ignores continue-on-error steps like Windows signing retry.
        self.assertEqual(c.classify([failed_step_job], {})["failed"], [])
        # Audit report checks step conclusions so real failures on soft-capacity legs fail closed.
        self.assertEqual(
            c.classify([failed_step_job], {}, check_step_failures=True)["failed"],
            ["audit (macos-arm64)"],
        )


class PmToolsEnvTests(unittest.TestCase):
    def test_strips_http_npm_mirror_and_keeps_https_mirror(self):
        from pathlib import Path

        import build_bundle

        env = build_bundle._pm_tools_env(
            Path("/tmp/bundle"),
            Path("/tmp/home"),
            {"npm_config_registry": "http://172.17.0.1:7879/npm/", "NPM_CONFIG_REGISTRY": "http://mirror/npm/"},
        )
        self.assertEqual(env["npm_config_registry"], "https://registry.npmjs.org/")
        self.assertNotIn("NPM_CONFIG_REGISTRY", env)

        https_env = build_bundle._pm_tools_env(
            Path("/tmp/bundle"),
            Path("/tmp/home"),
            {"NPM_CONFIG_REGISTRY": "https://corp.example/npm/"},
        )
        self.assertEqual(https_env["npm_config_registry"], "https://corp.example/npm/")
        self.assertNotIn("NPM_CONFIG_REGISTRY", https_env)


if __name__ == "__main__":
    unittest.main()
