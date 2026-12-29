"""Behaviour of slim/ci_legs.py: bundle-leg selection, workflow routing, and runner classification.

    python -m unittest discover -s slim/tests
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import build_bundle
import ci_legs as c

NOT_ACQUIRED = "The job was not acquired by Runner of type hosted even after multiple attempts"


def job(name: str, conclusion: str, runner: str = "", steps: int = 0) -> c.JobRecord:
    return c.JobRecord(
        job_id=0,
        name=name,
        conclusion=c.JobConclusion.parse(conclusion),
        runner_name=runner,
        steps=tuple(c.JobStep(name="", conclusion=c.JobConclusion.OTHER) for _ in range(steps)),
    )


class LegTests(unittest.TestCase):
    def targets(self, legs: list[c.LegSpec]) -> dict[str, str | tuple[str, ...]]:
        return {leg.target.value: leg.os for leg in legs}

    def test_push_builds_every_leg_on_the_pinned_arm_image(self):
        legs, skipped = c.select_legs("push", [], "")
        # Every target build_bundle.py can build ships from a release: each needs a leg.
        self.assertEqual(set(self.targets(legs)), set(build_bundle.TARGETS))
        self.assertEqual(self.targets(legs)["darwin-arm64"], c.DEFAULT_ARM_IMAGE)
        self.assertNotEqual(c.DEFAULT_ARM_IMAGE, "macos-latest")
        self.assertEqual(skipped, [])
        win_leg = next(leg for leg in legs if leg.target is c.Target.WIN32_X64)
        self.assertTrue(win_leg.sign_windows)
        self.assertTrue(win_leg.build_unpack)
        self.assertFalse(win_leg.install_xvfb)
        musl_leg = next(leg for leg in legs if leg.target is c.Target.LINUX_X64_MUSL)
        self.assertFalse(musl_leg.build_unpack)
        self.assertFalse(musl_leg.install_xvfb)
        arm_linux = next(leg for leg in legs if leg.target is c.Target.LINUX_ARM64)
        self.assertFalse(arm_linux.build_unpack)
        self.assertTrue(arm_linux.install_xvfb)

    def test_pr_skips_arm_and_says_so(self):
        legs, skipped = c.select_legs("pull_request", [], "")
        self.assertNotIn("darwin-arm64", self.targets(legs))
        self.assertEqual([s.target for s in skipped], [c.Target.DARWIN_ARM64])
        self.assertIn("ci:bundle-macos", skipped[0].reason)
        win_leg = next(leg for leg in legs if leg.target is c.Target.WIN32_X64)
        self.assertFalse(win_leg.sign_windows)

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


class WorkflowPlanTests(unittest.TestCase):
    def _base(self, **overrides) -> c.WorkflowInputs:
        defaults = {
            "event": c.EventName.PUSH,
            "ref": "refs/heads/main",
            "default_branch": "main",
            "repository": "talos-hq/hermes-slim",
            "run_id": "999",
        }
        defaults.update(overrides)
        return c.WorkflowInputs(**defaults)

    def test_main_push_enables_bundle_and_parity_not_win7_or_release(self):
        plan = c.plan_workflow(self._base())
        self.assertTrue(plan.run_bundle)
        self.assertTrue(plan.run_parity_gate)
        self.assertFalse(plan.run_release)
        self.assertFalse(plan.run_sign_windows_linux)
        self.assertFalse(plan.run_win7_python)
        self.assertFalse(plan.run_win7_candidate)
        self.assertEqual(plan.runner_pool, c.DELL_LINUX_X64_RUNNER)
        self.assertEqual(plan.runner_quick, c.FORGE_QUICK_RUNNER)
        darwin_arm = next(leg for leg in plan.legs if leg.target is c.Target.DARWIN_ARM64)
        self.assertTrue(darwin_arm.soft_capacity)
        win_x64 = next(leg for leg in plan.legs if leg.target is c.Target.WIN32_X64)
        self.assertFalse(win_x64.soft_capacity)
        outputs = plan.to_github_outputs()
        typed_plan = json.loads(outputs["plan"])
        self.assertTrue(typed_plan["run_bundle"])
        self.assertFalse(typed_plan["is_pr"])
        self.assertEqual(typed_plan["default_branch"], "main")
        self.assertEqual(json.loads(outputs["runner_pool"]), list(c.DELL_LINUX_X64_RUNNER))

    def test_fork_pr_forces_hosted_runners_and_disables_same_repo_prooft(self):
        plan = c.plan_workflow(
            self._base(
                event=c.EventName.PULL_REQUEST,
                pr_head_repo="contributor/hermes-slim",
            )
        )
        self.assertFalse(plan.is_same_repo_pr)
        self.assertEqual(plan.runner_pool, c.HOSTED_LINUX_RUNNER)
        self.assertEqual(plan.runner_quick, c.HOSTED_LINUX_RUNNER)
        self.assertFalse(plan.run_parity_gate)

    def test_same_repo_pr_uses_self_hosted_unless_hosted_mode(self):
        plan = c.plan_workflow(
            self._base(
                event=c.EventName.PULL_REQUEST,
                pr_head_repo="talos-hq/hermes-slim",
            )
        )
        self.assertTrue(plan.is_same_repo_pr)
        self.assertEqual(plan.runner_pool, c.DELL_LINUX_X64_RUNNER)

        hosted = c.plan_workflow(
            self._base(
                event=c.EventName.PULL_REQUEST,
                pr_head_repo="talos-hq/hermes-slim",
                runner_mode=c.RunnerMode.HOSTED,
            )
        )
        self.assertEqual(hosted.runner_pool, c.HOSTED_LINUX_RUNNER)
        self.assertEqual(hosted.runner_pool_trusted, c.HOSTED_LINUX_RUNNER)

    def test_release_tag_enables_release_and_sign_windows_linux_var(self):
        plan = c.plan_workflow(
            self._base(ref="refs/tags/v0.2.5", sign_windows_linux_var=True)
        )
        self.assertTrue(plan.run_release)
        self.assertTrue(plan.run_sign_windows_linux)
        darwin_arm = next(leg for leg in plan.legs if leg.target is c.Target.DARWIN_ARM64)
        self.assertFalse(darwin_arm.soft_capacity)

    def test_pr_metadata_projected_into_typed_bundle_plan(self):
        plan = c.plan_workflow(
            self._base(
                event=c.EventName.PULL_REQUEST,
                pr_head_repo="talos-hq/hermes-slim",
                pr_base_sha="aaaa1111",
                pr_head_sha="bbbb2222",
                pr_title="fix: slim CI",
            )
        )
        typed_plan = json.loads(plan.to_github_outputs()["plan"])
        self.assertTrue(typed_plan["is_pr"])
        self.assertTrue(typed_plan["is_same_repo_pr"])
        self.assertEqual(typed_plan["pr_base_sha"], "aaaa1111")
        self.assertEqual(typed_plan["pr_head_sha"], "bbbb2222")
        self.assertEqual(typed_plan["pr_title"], "fix: slim CI")

    def test_win7_candidate_sign_on_default_branch_routes_all_win7_jobs(self):
        plan = c.plan_workflow(
            self._base(
                event=c.EventName.WORKFLOW_DISPATCH,
                win7_candidate_sign=True,
                run_id="4242",
            )
        )
        self.assertFalse(plan.run_bundle)
        self.assertTrue(plan.run_win7_python)
        self.assertTrue(plan.run_win7_python_sign)
        self.assertTrue(plan.run_win7_pydantic)
        self.assertTrue(plan.run_win7_candidate)
        self.assertTrue(plan.run_win7_candidate_sign)
        self.assertEqual(plan.win7_runtime_run_id, "4242")
        self.assertEqual(plan.win7_wheel_run_id, "4242")

    def test_win7_unsigned_candidate_uses_supplied_run_ids(self):
        plan = c.plan_workflow(
            self._base(
                event=c.EventName.WORKFLOW_DISPATCH,
                ref="refs/heads/feature",
                win7_runtime_run="111",
                win7_wheel_run="222",
            )
        )
        self.assertFalse(plan.run_bundle)
        self.assertFalse(plan.run_win7_python)
        self.assertTrue(plan.run_win7_candidate)
        self.assertFalse(plan.run_win7_candidate_sign)
        self.assertEqual(plan.win7_runtime_run_id, "111")
        self.assertEqual(plan.win7_wheel_run_id, "222")

    def test_win7_dispatch_rejects_inconsistent_inputs(self):
        bad_cases = (
            {"win7_runtime_run": "111"},
            {"win7_wheel_run": "222"},
            {"win7_pydantic": True},
            {"win7_python_sign": True},
            {"win7_candidate_sign": True, "ref": "refs/heads/other"},
            {"win7_candidate_sign": True, "win7_runtime_run": "111", "win7_wheel_run": "222"},
        )
        for case in bad_cases:
            with self.assertRaises(ValueError, msg=str(case)):
                c.plan_workflow(self._base(event=c.EventName.WORKFLOW_DISPATCH, **case))


class ClassifyTests(unittest.TestCase):
    def test_zero_step_not_acquired_cancel_is_capacity_not_failure(self):
        jobs = [
            job("bundle (darwin-arm64, macos-15)", "cancelled"),
            job("bundle (linux-x64, ubuntu-latest)", "success", "GitHub Actions 1", 16),
        ]
        report = c.classify(jobs, {"bundle (darwin-arm64, macos-15)": [NOT_ACQUIRED]})
        self.assertEqual(report.not_acquired, ("bundle (darwin-arm64, macos-15)",))
        self.assertEqual(report.failed, ())

    def test_real_failure_and_cancel_after_steps_still_fail(self):
        jobs = [
            job("bundle (win32-x64, windows-latest)", "failure", "GitHub Actions 2", 9),
            job("bundle (darwin-x64, macos-15-intel)", "cancelled", "GitHub Actions 3", 4),
        ]
        report = c.classify(jobs, {})
        self.assertEqual(sorted(report.failed), sorted(j.name for j in jobs))
        self.assertEqual(report.not_acquired, ())

    def test_zero_step_cancel_without_the_annotation_is_not_excused(self):
        report = c.classify(
            [job("bundle (darwin-arm64, macos-15)", "cancelled")],
            {"bundle (darwin-arm64, macos-15)": ["Canceling since a higher priority waiting request exists"]},
        )
        self.assertEqual(report.not_acquired, ())
        self.assertEqual(report.superseded, ("bundle (darwin-arm64, macos-15)",))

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
        self.assertEqual(report.not_acquired, ("audit (macos-arm64)",))
        self.assertEqual(report.failed, ())

    def test_audit_continue_on_error_step_failure_still_fails_when_checked(self):
        failed_step_job = c.JobRecord.from_github_json({
            "name": "audit (macos-arm64)",
            "conclusion": "success",
            "runner_name": "GitHub Actions 9",
            "steps": [
                {"name": "Checkout", "conclusion": "success"},
                {"name": "Install and audit", "conclusion": "failure"},
            ],
        })
        # Default (bundle-report) ignores continue-on-error steps like Windows signing retry.
        self.assertEqual(c.classify([failed_step_job], {}).failed, ())
        # Audit report checks step conclusions so real failures on soft-capacity legs fail closed.
        self.assertEqual(
            c.classify([failed_step_job], {}, check_step_failures=True).failed,
            ("audit (macos-arm64)",),
        )

    def test_hosted_macos_empty_runner_cancel_excused_on_non_release_even_without_annotation(self):
        jobs = [
            job("unit", "success", "dell-1", 5),
            job("zstd-helpers", "success", "dell-2", 4),
            job("bundle (darwin-arm64, macos-26, true, false, false)", "cancelled", "", 0),
            job("bundle (win32-x64, windows-latest, true, false, true)", "success", "GitHub Actions 1", 16),
        ]
        report = c.classify(
            jobs,
            {},
            soft_capacity_substrings=("darwin-arm64",),
            strict_capacity=False,
            required_jobs=("unit", "zstd-helpers"),
        )
        self.assertEqual(report.failed, ())
        self.assertEqual(report.not_acquired, ("bundle (darwin-arm64, macos-26, true, false, false)",))
        summary = "\n".join(c.format_report(report, heading="Bundle legs"))
        self.assertIn(c.RUNNER_CAPACITY_CANCELLED, summary)

    def test_hosted_macos_capacity_cancel_fails_closed_on_release_runs(self):
        jobs = [
            job("unit", "success", "dell-1", 5),
            job("zstd-helpers", "success", "dell-2", 4),
            job("bundle (darwin-arm64, macos-26, true, false, false)", "cancelled", "", 0),
        ]
        report = c.classify(
            jobs,
            {"bundle (darwin-arm64, macos-26, true, false, false)": [NOT_ACQUIRED]},
            soft_capacity_substrings=("darwin-arm64",),
            strict_capacity=True,
            required_jobs=("unit", "zstd-helpers"),
        )
        self.assertEqual(report.failed, ("bundle (darwin-arm64, macos-26, true, false, false)",))
        self.assertEqual(report.not_acquired, ())

    def test_soft_capacity_substring_checks_darwin_arm64_step_failures_without_tripping_win32_retry(self):
        win_retry_ok = c.JobRecord.from_github_json({
            "name": "bundle (win32-arm64, windows-11-arm, true, false, true)",
            "conclusion": "success",
            "runner_name": "GitHub Actions 7",
            "steps": [
                {"name": "Sign Windows binaries", "conclusion": "failure"},
                {"name": "Retry signing remaining Windows binaries", "conclusion": "success"},
            ],
        })
        darwin_masked_fail = c.JobRecord.from_github_json({
            "name": "bundle (darwin-arm64, macos-26, true, false, false)",
            "conclusion": "success",
            "runner_name": "GitHub Actions 8",
            "steps": [
                {"name": "Stage bundle", "conclusion": "failure"},
            ],
        })
        report = c.classify(
            [win_retry_ok, darwin_masked_fail],
            {},
            soft_capacity_substrings=("darwin-arm64",),
        )
        self.assertEqual(report.failed, ("bundle (darwin-arm64, macos-26, true, false, false)",))

    def test_required_jobs_fail_closed_when_missing_or_failed(self):
        jobs = [
            job("unit", "failure", "dell-1", 5),
            job("bundle (linux-x64, ubuntu-latest)", "success", "dell-2", 12),
        ]
        report = c.classify(jobs, {}, required_jobs=("unit", "zstd-helpers"))
        self.assertEqual(report.failed, ("unit", "zstd-helpers"))


class PmToolsEnvTests(unittest.TestCase):
    def test_strips_http_npm_mirror_and_keeps_https_mirror(self):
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
