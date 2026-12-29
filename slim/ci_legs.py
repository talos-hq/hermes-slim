"""Bundle-leg selection, workflow routing, and honest reporting for .github/workflows/slim-bundle.yml.

GitHub's macOS arm64 pool sometimes gives up on a job without ever assigning a runner: the job
is cancelled about 15 minutes after it is queued, with runner_name "", zero steps and the
annotation "The job was not acquired by Runner of type hosted even after multiple attempts".
The window is GitHub's (three acquisition attempts; measured at 15m01s, 15m02s and 16m54s on
this repository), not a timeout set in this repository. That cancel says nothing about the
code, so the report below names it as a capacity miss and fails only on real build failures.

    python3 slim/ci_legs.py plan     # workflow routing + runner selection + matrix -> $GITHUB_OUTPUT
    python3 slim/ci_legs.py matrix   # EVENT, LABELS, ARM_IMAGE -> $GITHUB_OUTPUT include=
    python3 slim/ci_legs.py report   # GH_REPO, RUN_ID -> step summary; exit 1 on a real failure
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TypedDict

try:
    from slim import _env
    from slim._env import EnvKey
except ImportError:
    import _env
    from _env import EnvKey

# GitHub's macos-15 arm64 pool stopped assigning runners to this repo (#122); macos-26 (what
# macos-latest points at) is assigned within minutes. Bundles carry no code compiled for the
# build host's OS: wheels are prebuilt and build_zstd.sh targets macOS 11.
DEFAULT_ARM_IMAGE = "macos-26"
OPT_IN_LABEL = "ci:bundle-macos"
NOT_ACQUIRED = "not acquired by Runner"
SUPERSEDED_MARKER = "higher priority waiting request"
RUNNER_CAPACITY_CANCELLED = "RUNNER_CAPACITY_CANCELLED"
HOSTED_LINUX_RUNNER = "ubuntu-latest"
FORGE_QUICK_RUNNER: tuple[str, ...] = ("self-hosted", "forge-quick")
DELL_LINUX_X64_RUNNER: tuple[str, ...] = ("self-hosted", "Linux", "X64", "forge-pool")


class Target(Enum):
    WIN32_X64 = "win32-x64"
    WIN32_ARM64 = "win32-arm64"
    DARWIN_X64 = "darwin-x64"
    DARWIN_ARM64 = "darwin-arm64"
    LINUX_X64 = "linux-x64"
    LINUX_ARM64 = "linux-arm64"
    LINUX_X64_MUSL = "linux-x64-musl"

    @property
    def is_windows(self) -> bool:
        return self in (Target.WIN32_X64, Target.WIN32_ARM64)

    @property
    def is_linux(self) -> bool:
        return self in (Target.LINUX_X64, Target.LINUX_ARM64, Target.LINUX_X64_MUSL)


class EventName(Enum):
    PUSH = "push"
    PULL_REQUEST = "pull_request"
    WORKFLOW_DISPATCH = "workflow_dispatch"
    OTHER = ""

    @classmethod
    def parse(cls, raw: str) -> EventName:
        for member in cls:
            if member is not cls.OTHER and member.value == raw:
                return member
        return cls.OTHER


class JobConclusion(Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    OTHER = ""

    @classmethod
    def parse(cls, raw: object) -> JobConclusion:
        if isinstance(raw, str):
            for member in cls:
                if member is not cls.OTHER and member.value == raw:
                    return member
        return cls.OTHER


class RunnerMode(Enum):
    SELF_HOSTED = "self-hosted"
    HOSTED = "hosted"

    @classmethod
    def parse(cls, raw: str) -> RunnerMode:
        return cls.HOSTED if raw.strip().lower() == cls.HOSTED.value else cls.SELF_HOSTED


class CliCommand(Enum):
    PLAN = "plan"
    MATRIX = "matrix"
    REPORT = "report"

    @classmethod
    def parse(cls, raw: str) -> CliCommand:
        for member in cls:
            if member.value == raw:
                return member
        raise SystemExit(f"unknown ci_legs command: {raw!r}")


@dataclass(frozen=True)
class LegSpec:
    target: Target
    os: str | tuple[str, ...]
    container: str | None = None
    sign_windows: bool = False
    soft_capacity: bool = False

    @property
    def build_unpack(self) -> bool:
        return self.container is None and self.target is not Target.LINUX_ARM64

    @property
    def install_xvfb(self) -> bool:
        return self.target.is_linux and self.container is None

    def to_matrix_dict(self) -> dict[str, object]:
        entry: dict[str, object] = {
            "target": self.target.value,
            "os": list(self.os) if isinstance(self.os, tuple) else self.os,
            "build_unpack": self.build_unpack,
            "install_xvfb": self.install_xvfb,
            "sign_windows": self.sign_windows,
            "soft_capacity": self.soft_capacity,
        }
        if self.container is not None:
            entry["container"] = self.container
        return entry


@dataclass(frozen=True)
class SkippedLeg:
    target: Target
    reason: str


@dataclass(frozen=True)
class JobStep:
    name: str
    conclusion: JobConclusion


@dataclass(frozen=True)
class JobRecord:
    job_id: int
    name: str
    conclusion: JobConclusion
    runner_name: str
    steps: tuple[JobStep, ...]

    @property
    def never_ran(self) -> bool:
        return not self.runner_name and not self.steps

    @classmethod
    def from_github_json(cls, raw: Mapping[str, object]) -> JobRecord:
        raw_steps = raw.get("steps")
        steps: list[JobStep] = []
        if isinstance(raw_steps, list):
            for step in raw_steps:
                if isinstance(step, Mapping):
                    steps.append(
                        JobStep(
                            name=str(step.get("name") or ""),
                            conclusion=JobConclusion.parse(step.get("conclusion")),
                        )
                    )
        raw_id = raw.get("id", 0)
        return cls(
            job_id=int(raw_id) if isinstance(raw_id, int) else 0,
            name=str(raw.get("name") or ""),
            conclusion=JobConclusion.parse(raw.get("conclusion")),
            runner_name=str(raw.get("runner_name") or ""),
            steps=tuple(steps),
        )


@dataclass(frozen=True)
class ClassifyReport:
    failed: tuple[str, ...] = ()
    not_acquired: tuple[str, ...] = ()
    superseded: tuple[str, ...] = ()

    @property
    def has_issues(self) -> bool:
        return bool(self.failed or self.not_acquired or self.superseded)


@dataclass(frozen=True)
class WorkflowInputs:
    event: EventName
    ref: str
    default_branch: str
    repository: str
    pr_head_repo: str = ""
    pr_base_sha: str = ""
    pr_head_sha: str = ""
    pr_title: str = ""
    labels: tuple[str, ...] = ()
    arm_image: str = ""
    runner_mode: RunnerMode = RunnerMode.SELF_HOSTED
    run_id: str = ""
    win7_python_only: bool = False
    win7_python_sign: bool = False
    win7_pydantic: bool = False
    win7_candidate_sign: bool = False
    win7_runtime_run: str = ""
    win7_wheel_run: str = ""
    sign_windows_linux_input: bool = False
    sign_windows_linux_var: bool = False


class BundlePlanWire(TypedDict):
    is_same_repo_pr: bool
    is_pr: bool
    run_bundle: bool
    run_win7_python: bool
    run_win7_python_sign: bool
    run_win7_pydantic: bool
    run_win7_candidate: bool
    run_win7_candidate_sign: bool
    run_parity_gate: bool
    run_sign_windows_linux: bool
    run_release: bool
    win7_runtime_run_id: str
    win7_wheel_run_id: str
    pr_base_sha: str
    pr_head_sha: str
    pr_title: str
    default_branch: str


@dataclass(frozen=True)
class BundlePlan:
    """Typed JSON plan emitted by the Stage-1 `legs` job (`# ci-plan: slim/ci_legs.py::BundlePlan`)."""

    is_same_repo_pr: bool
    is_pr: bool
    run_bundle: bool
    run_win7_python: bool
    run_win7_python_sign: bool
    run_win7_pydantic: bool
    run_win7_candidate: bool
    run_win7_candidate_sign: bool
    run_parity_gate: bool
    run_sign_windows_linux: bool
    run_release: bool
    win7_runtime_run_id: str
    win7_wheel_run_id: str
    pr_base_sha: str
    pr_head_sha: str
    pr_title: str
    default_branch: str

    def to_wire(self) -> BundlePlanWire:
        return {
            "is_same_repo_pr": self.is_same_repo_pr,
            "is_pr": self.is_pr,
            "run_bundle": self.run_bundle,
            "run_win7_python": self.run_win7_python,
            "run_win7_python_sign": self.run_win7_python_sign,
            "run_win7_pydantic": self.run_win7_pydantic,
            "run_win7_candidate": self.run_win7_candidate,
            "run_win7_candidate_sign": self.run_win7_candidate_sign,
            "run_parity_gate": self.run_parity_gate,
            "run_sign_windows_linux": self.run_sign_windows_linux,
            "run_release": self.run_release,
            "win7_runtime_run_id": self.win7_runtime_run_id,
            "win7_wheel_run_id": self.win7_wheel_run_id,
            "pr_base_sha": self.pr_base_sha,
            "pr_head_sha": self.pr_head_sha,
            "pr_title": self.pr_title,
            "default_branch": self.default_branch,
        }


@dataclass(frozen=True)
class WorkflowPlan:
    legs: tuple[LegSpec, ...]
    skipped: tuple[SkippedLeg, ...]
    is_same_repo_pr: bool
    is_pr: bool
    run_bundle: bool
    run_win7_python: bool
    run_win7_python_sign: bool
    run_win7_pydantic: bool
    run_win7_candidate: bool
    run_win7_candidate_sign: bool
    run_parity_gate: bool
    run_sign_windows_linux: bool
    run_release: bool
    runner_quick: str | tuple[str, ...]
    runner_pool: str | tuple[str, ...]
    runner_pool_trusted: str | tuple[str, ...]
    win7_runtime_run_id: str
    win7_wheel_run_id: str
    pr_base_sha: str = ""
    pr_head_sha: str = ""
    pr_title: str = ""
    default_branch: str = ""

    def to_bundle_plan(self) -> BundlePlan:
        return BundlePlan(
            is_same_repo_pr=self.is_same_repo_pr,
            is_pr=self.is_pr,
            run_bundle=self.run_bundle,
            run_win7_python=self.run_win7_python,
            run_win7_python_sign=self.run_win7_python_sign,
            run_win7_pydantic=self.run_win7_pydantic,
            run_win7_candidate=self.run_win7_candidate,
            run_win7_candidate_sign=self.run_win7_candidate_sign,
            run_parity_gate=self.run_parity_gate,
            run_sign_windows_linux=self.run_sign_windows_linux,
            run_release=self.run_release,
            win7_runtime_run_id=self.win7_runtime_run_id,
            win7_wheel_run_id=self.win7_wheel_run_id,
            pr_base_sha=self.pr_base_sha,
            pr_head_sha=self.pr_head_sha,
            pr_title=self.pr_title,
            default_branch=self.default_branch,
        )

    def to_github_outputs(self) -> dict[str, str]:
        def _runner_json(runner: str | tuple[str, ...]) -> str:
            return json.dumps(list(runner) if isinstance(runner, tuple) else runner)

        return {
            "plan": json.dumps(self.to_bundle_plan().to_wire(), separators=(",", ":")),
            "include": json.dumps([leg.to_matrix_dict() for leg in self.legs]),
            "runner_quick": _runner_json(self.runner_quick),
            "runner_pool": _runner_json(self.runner_pool),
            "runner_pool_trusted": _runner_json(self.runner_pool_trusted),
        }


LEGS: tuple[LegSpec, ...] = (
    LegSpec(target=Target.WIN32_X64, os="windows-latest"),
    LegSpec(target=Target.WIN32_ARM64, os="windows-11-arm"),
    LegSpec(target=Target.DARWIN_X64, os="macos-15-intel"),
    LegSpec(target=Target.DARWIN_ARM64, os=DEFAULT_ARM_IMAGE),
    LegSpec(target=Target.LINUX_X64, os=HOSTED_LINUX_RUNNER),
    LegSpec(target=Target.LINUX_ARM64, os="ubuntu-24.04-arm"),
    LegSpec(target=Target.LINUX_X64_MUSL, os=HOSTED_LINUX_RUNNER, container="alpine:3.22"),
)


def select_legs(
    event: EventName | str,
    labels: Sequence[str],
    arm_image: str,
    *,
    use_dell_linux: bool = False,
    is_release: bool = False,
) -> tuple[list[LegSpec], list[SkippedLeg]]:
    """Return (legs, skipped). Unlabelled PRs skip darwin-arm64, and the reason is returned."""
    parsed_event = event if isinstance(event, EventName) else EventName.parse(event)
    image = arm_image or DEFAULT_ARM_IMAGE
    is_non_pr = parsed_event is not EventName.PULL_REQUEST
    legs: list[LegSpec] = []
    for leg in LEGS:
        runner_os = leg.os
        if leg.target is Target.DARWIN_ARM64:
            runner_os = image
        elif leg.target is Target.LINUX_X64 and use_dell_linux:
            runner_os = DELL_LINUX_X64_RUNNER
        legs.append(
            LegSpec(
                target=leg.target,
                os=runner_os,
                container=leg.container,
                sign_windows=leg.target.is_windows and is_non_pr,
                # GitHub's hosted macOS arm64 pool regularly cancels jobs after ~15m with
                # empty runner_name (zero runner acquired). Allow non-release runs to mark
                # darwin-arm64 soft_capacity while bundle-report fails closed on any real
                # step failure or on release tag runs.
                soft_capacity=leg.target is Target.DARWIN_ARM64 and not is_release,
            )
        )
    if parsed_event is EventName.PULL_REQUEST and OPT_IN_LABEL not in labels:
        reason = (
            f"darwin-arm64 not built on this PR: GitHub's macOS arm64 pool often cancels "
            f"jobs without assigning a runner. Add the {OPT_IN_LABEL} label to build it."
        )
        return (
            [leg for leg in legs if leg.target is not Target.DARWIN_ARM64],
            [SkippedLeg(target=Target.DARWIN_ARM64, reason=reason)],
        )
    return legs, []


def validate_win7_dispatch(inputs: WorkflowInputs) -> str | None:
    """Return an error message if Windows 7 workflow_dispatch inputs are inconsistent, else None."""
    any_win7 = any((
        inputs.win7_python_only,
        inputs.win7_python_sign,
        inputs.win7_pydantic,
        inputs.win7_candidate_sign,
        bool(inputs.win7_runtime_run),
        bool(inputs.win7_wheel_run),
    ))
    if inputs.event is not EventName.WORKFLOW_DISPATCH or not any_win7:
        return None
    on_default = bool(inputs.default_branch) and inputs.ref == f"refs/heads/{inputs.default_branch}"
    runtime_xor_wheel = bool(inputs.win7_runtime_run) != bool(inputs.win7_wheel_run)
    bad_subflag = (inputs.win7_pydantic or inputs.win7_python_sign) and not (
        inputs.win7_python_only or inputs.win7_candidate_sign
    )
    sign_off_default = (inputs.win7_python_sign or inputs.win7_candidate_sign) and not on_default
    sign_with_external = inputs.win7_candidate_sign and (
        bool(inputs.win7_runtime_run) or bool(inputs.win7_wheel_run)
    )
    if runtime_xor_wheel or bad_subflag or sign_off_default or sign_with_external:
        return (
            "Supply both source run IDs for an unsigned candidate, use win7_python_only for "
            "runtime and wheel builds, or dispatch signing on the default branch using same-run inputs."
        )
    return None


def plan_workflow(inputs: WorkflowInputs) -> WorkflowPlan:
    """Compute all workflow gates, runner labels, and bundle matrix entries for slim-bundle.yml."""
    error = validate_win7_dispatch(inputs)
    if error is not None:
        raise ValueError(error)

    is_pr = inputs.event is EventName.PULL_REQUEST
    same_repo_pr = is_pr and bool(inputs.repository) and inputs.pr_head_repo == inputs.repository
    can_use_self_hosted = inputs.runner_mode is RunnerMode.SELF_HOSTED and (not is_pr or same_repo_pr)
    trusted_self_hosted = inputs.runner_mode is RunnerMode.SELF_HOSTED

    on_default = bool(inputs.default_branch) and inputs.ref == f"refs/heads/{inputs.default_branch}"
    any_win7 = any((
        inputs.win7_python_only,
        inputs.win7_python_sign,
        inputs.win7_pydantic,
        inputs.win7_candidate_sign,
        bool(inputs.win7_runtime_run),
        bool(inputs.win7_wheel_run),
    ))
    run_bundle = not any_win7
    run_win7_python = inputs.win7_python_only or (inputs.win7_candidate_sign and on_default)
    run_win7_python_sign = (inputs.win7_python_sign or inputs.win7_candidate_sign) and on_default
    run_win7_pydantic = inputs.win7_pydantic or (inputs.win7_candidate_sign and on_default)
    run_win7_candidate = (
        (not inputs.win7_candidate_sign and bool(inputs.win7_runtime_run) and bool(inputs.win7_wheel_run))
        or (inputs.win7_candidate_sign and on_default)
    )
    run_win7_candidate_sign = inputs.win7_candidate_sign and on_default

    run_release = run_bundle and inputs.ref.startswith("refs/tags/v")
    legs, skipped = select_legs(
        inputs.event,
        inputs.labels,
        inputs.arm_image,
        use_dell_linux=can_use_self_hosted,
        is_release=run_release,
    )
    return WorkflowPlan(
        legs=tuple(legs),
        skipped=tuple(skipped),
        is_same_repo_pr=same_repo_pr,
        is_pr=is_pr,
        run_bundle=run_bundle,
        run_win7_python=run_win7_python,
        run_win7_python_sign=run_win7_python_sign,
        run_win7_pydantic=run_win7_pydantic,
        run_win7_candidate=run_win7_candidate,
        run_win7_candidate_sign=run_win7_candidate_sign,
        run_parity_gate=run_bundle and not is_pr,
        run_sign_windows_linux=run_bundle and not is_pr and (
            inputs.sign_windows_linux_input or inputs.sign_windows_linux_var
        ),
        run_release=run_release,
        runner_quick=FORGE_QUICK_RUNNER if can_use_self_hosted else HOSTED_LINUX_RUNNER,
        runner_pool=DELL_LINUX_X64_RUNNER if can_use_self_hosted else HOSTED_LINUX_RUNNER,
        runner_pool_trusted=DELL_LINUX_X64_RUNNER if trusted_self_hosted else HOSTED_LINUX_RUNNER,
        win7_runtime_run_id=inputs.run_id if inputs.win7_candidate_sign else inputs.win7_runtime_run,
        win7_wheel_run_id=inputs.run_id if inputs.win7_candidate_sign else inputs.win7_wheel_run,
        pr_base_sha=inputs.pr_base_sha,
        pr_head_sha=inputs.pr_head_sha,
        pr_title=inputs.pr_title,
        default_branch=inputs.default_branch,
    )


def _is_hosted_macos_leg(name: str) -> bool:
    lower = name.lower()
    return "darwin-arm64" in lower or "macos-" in lower


def _is_superseded_annotation(msgs: Sequence[str]) -> bool:
    return any(SUPERSEDED_MARKER in msg for msg in msgs)


def classify(
    jobs: Sequence[JobRecord],
    annotations: Mapping[str, Sequence[str]],
    *,
    check_step_failures: bool = False,
    soft_capacity_substrings: Sequence[str] = (),
    strict_capacity: bool = False,
    required_jobs: Sequence[str] = (),
) -> ClassifyReport:
    """Sort finished jobs into failed / not_acquired / superseded. annotations: name -> messages.

    - Unassigned hosted macOS capacity cancellations (`conclusion == cancelled` and empty
      `runner_name` with zero steps, without a concurrency-superseded annotation) are classified
      as `not_acquired` (`RUNNER_CAPACITY_CANCELLED`) on non-release runs, and fail closed when
      `strict_capacity=True` (e.g., release tags).
    - When `check_step_failures` is True or a job name matches `soft_capacity_substrings`, a job
      whose job-level conclusion is `success` (masked by job-level `continue-on-error: true`) is
      still classified as `failed` if any step inside it failed or timed out.
    - Every job listed in `required_jobs` must appear in `jobs` with `conclusion == success`.
    """
    failed: list[str] = []
    not_acquired: list[str] = []
    superseded: list[str] = []
    by_name = {job.name: job for job in jobs}
    for req in required_jobs:
        req_job = by_name.get(req)
        if req_job is None or req_job.conclusion is not JobConclusion.SUCCESS:
            failed.append(req)
    req_set = set(required_jobs)
    for job in jobs:
        if job.name in req_set:
            continue
        msgs = annotations.get(job.name, ())
        has_not_acquired = any(NOT_ACQUIRED in msg for msg in msgs)
        is_macos_unassigned_cancel = (
            job.conclusion is JobConclusion.CANCELLED
            and job.never_ran
            and _is_hosted_macos_leg(job.name)
            and not _is_superseded_annotation(msgs)
        )
        if job.conclusion in (JobConclusion.FAILURE, JobConclusion.TIMED_OUT):
            if not strict_capacity and job.never_ran and has_not_acquired:
                not_acquired.append(job.name)
            else:
                failed.append(job.name)
        elif job.conclusion is JobConclusion.CANCELLED:
            if not job.never_ran:
                failed.append(job.name)
            elif has_not_acquired or is_macos_unassigned_cancel:
                if strict_capacity:
                    failed.append(job.name)
                else:
                    not_acquired.append(job.name)
            else:
                superseded.append(job.name)
        elif job.conclusion is JobConclusion.SUCCESS and (
            check_step_failures or any(sub in job.name for sub in soft_capacity_substrings)
        ):
            if any(
                step.conclusion in (JobConclusion.FAILURE, JobConclusion.TIMED_OUT)
                for step in job.steps
            ):
                failed.append(job.name)
    return ClassifyReport(
        failed=tuple(failed),
        not_acquired=tuple(not_acquired),
        superseded=tuple(superseded),
    )


def _gh_lines(path: str, jq: str) -> list[object]:
    out = subprocess.run(
        ["gh", "api", "--paginate", path, "--jq", jq],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    ).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def _write_github_output(outputs: Mapping[str, str]) -> None:
    with open(_env.require(EnvKey.GITHUB_OUTPUT), "a", encoding="utf-8") as out:
        out.writelines(f"{key}={value}\n" for key, value in outputs.items())


def _plan(_argv: Sequence[str] = ()) -> int:
    labels = tuple(x for x in _env.get_str(EnvKey.LABELS).split(",") if x)
    inputs = WorkflowInputs(
        event=EventName.parse(_env.get_str(EnvKey.EVENT)),
        ref=_env.get_str(EnvKey.GITHUB_REF),
        default_branch=_env.get_str(EnvKey.DEFAULT_BRANCH),
        repository=_env.get_str(EnvKey.GITHUB_REPOSITORY),
        pr_head_repo=_env.get_str(EnvKey.PR_HEAD_REPO),
        pr_base_sha=_env.get_str(EnvKey.PR_BASE_SHA),
        pr_head_sha=_env.get_str(EnvKey.PR_HEAD_SHA),
        pr_title=_env.get_str(EnvKey.PR_TITLE),
        labels=labels,
        arm_image=_env.get_str(EnvKey.ARM_IMAGE),
        runner_mode=RunnerMode.parse(_env.get_str(EnvKey.SLIM_RUNNER_MODE)),
        run_id=_env.get_str(EnvKey.GITHUB_RUN_ID),
        win7_python_only=_env.flag(EnvKey.WIN7_PYTHON_ONLY),
        win7_python_sign=_env.flag(EnvKey.WIN7_PYTHON_SIGN),
        win7_pydantic=_env.flag(EnvKey.WIN7_PYDANTIC),
        win7_candidate_sign=_env.flag(EnvKey.WIN7_CANDIDATE_SIGN),
        win7_runtime_run=_env.get_str(EnvKey.WIN7_RUNTIME_RUN).strip(),
        win7_wheel_run=_env.get_str(EnvKey.WIN7_WHEEL_RUN).strip(),
        sign_windows_linux_input=_env.flag(EnvKey.SIGN_WINDOWS_LINUX),
        sign_windows_linux_var=_env.flag(EnvKey.SLIM_SIGN_WINDOWS_LINUX),
    )
    try:
        plan = plan_workflow(inputs)
    except ValueError as exc:
        print(f"::error::{exc}")
        return 1
    _write_github_output(plan.to_github_outputs())
    for skipped in plan.skipped:
        print(f"::notice title={skipped.target.value} skipped::{skipped.reason}")
    print("bundle legs:", ", ".join(f"{leg.target.value}={leg.os}" for leg in plan.legs))
    return 0


def _matrix(_argv: Sequence[str] = ()) -> int:
    labels = [x for x in _env.get_str(EnvKey.LABELS).split(",") if x]
    use_dell = _env.flag(EnvKey.USE_DELL_LINUX)
    legs, skipped = select_legs(
        _env.get_str(EnvKey.EVENT),
        labels,
        _env.get_str(EnvKey.ARM_IMAGE),
        use_dell_linux=use_dell,
    )
    _write_github_output({"include": json.dumps([leg.to_matrix_dict() for leg in legs])})
    for leg in skipped:
        print(f"::notice title={leg.target.value} skipped::{leg.reason}")
    print("bundle legs:", ", ".join(f"{leg.target.value}={leg.os}" for leg in legs))
    return 0


def format_report(report: ClassifyReport, *, heading: str = "Bundle & verify legs") -> list[str]:
    lines = [f"## {heading}", ""]
    for name in report.not_acquired:
        if name.startswith("verify ("):
            lines.append(f"- VERIFY MISS ({RUNNER_CAPACITY_CANCELLED}, GitHub capacity, no step ran): {name}")
        else:
            lines.append(f"- {RUNNER_CAPACITY_CANCELLED} (GitHub capacity, runner_name empty, no step ran): {name}")
    lines.extend(f"- superseded before start: {n}" for n in report.superseded)
    lines.extend(f"- BUILD FAILURE: {n}" for n in report.failed)
    if not report.has_issues:
        lines.append("- every leg ran and passed")
    return lines


def _report(argv: Sequence[str] = ()) -> int:
    ap = argparse.ArgumentParser(prog="ci_legs.py report")
    ap.add_argument(
        "--prefix",
        action="append",
        default=[],
        help="Job name prefix to include (repeatable; default: 'bundle (' and 'verify (')",
    )
    ap.add_argument(
        "--heading",
        default="Bundle & verify legs",
        help="Markdown heading for the step summary",
    )
    ap.add_argument(
        "--check-step-failures",
        action="store_true",
        help="Fail jobs whose steps failed even when job-level continue-on-error masked the conclusion",
    )
    ap.add_argument(
        "--soft-capacity-match",
        action="append",
        default=[],
        help="Check step-level failures on jobs whose name contains this substring (repeatable)",
    )
    ap.add_argument(
        "--require-job",
        action="append",
        default=[],
        help="Exact job name that must exist in the run attempt with conclusion == success (repeatable)",
    )
    ap.add_argument(
        "--strict-capacity",
        default="false",
        help="Boolean flag ('true'/'false'): when true (e.g. release tags), capacity cancellations fail closed",
    )
    ns = ap.parse_args(list(argv))
    prefixes = tuple(ns.prefix) if ns.prefix else ("bundle (", "verify (")
    required_jobs = tuple(ns.require_job)
    strict_capacity = _env.flag_value(str(ns.strict_capacity))

    repo, run = _env.require(EnvKey.GH_REPO), _env.require(EnvKey.RUN_ID)
    attempt = _env.get_str(EnvKey.GITHUB_RUN_ATTEMPT).strip()
    jobs_path = (
        f"repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100"
        if attempt
        else f"repos/{repo}/actions/runs/{run}/jobs?per_page=100"
    )
    raw_jobs = _gh_lines(jobs_path, ".jobs[] | tojson")
    required_set = set(required_jobs)
    jobs = [
        JobRecord.from_github_json(raw)
        for raw in raw_jobs
        if isinstance(raw, Mapping)
        and (
            str(raw.get("name") or "").startswith(prefixes)
            or str(raw.get("name") or "") in required_set
        )
    ]
    annotations: dict[str, list[str]] = {}
    for job in jobs:
        if job.name in required_set:
            continue
        if job.conclusion in (JobConclusion.CANCELLED, JobConclusion.FAILURE, JobConclusion.TIMED_OUT):
            raw_msgs = _gh_lines(f"repos/{repo}/check-runs/{job.job_id}/annotations", ".[].message | tojson")
            annotations[job.name] = [str(m) for m in raw_msgs]
    report = classify(
        jobs,
        annotations,
        check_step_failures=ns.check_step_failures,
        soft_capacity_substrings=tuple(ns.soft_capacity_match),
        strict_capacity=strict_capacity,
        required_jobs=required_jobs,
    )
    for name in report.not_acquired:
        print(
            f"::warning title={RUNNER_CAPACITY_CANCELLED}::{name} was cancelled with empty runner_name "
            "(zero runner acquired, zero steps). Hosted macOS capacity miss, not a build failure."
        )
    for name in report.failed:
        print(f"::error title=Required job failed::{name}")
    lines = format_report(report, heading=ns.heading)
    summary = _env.get(EnvKey.GITHUB_STEP_SUMMARY)
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 1 if report.failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise SystemExit("usage: ci_legs.py {plan|matrix|report} [args...]")
    cmd = CliCommand.parse(args[0])
    handlers = {
        CliCommand.PLAN: _plan,
        CliCommand.MATRIX: _matrix,
        CliCommand.REPORT: _report,
    }
    return handlers[cmd](args[1:])


if __name__ == "__main__":
    sys.exit(main())
