"""Bundle-leg selection and honest reporting for .github/workflows/slim-bundle.yml.

GitHub's macOS arm64 pool sometimes gives up on a job without ever assigning a runner: the job
is cancelled about 15 minutes after it is queued, with runner_name "", zero steps and the
annotation "The job was not acquired by Runner of type hosted even after multiple attempts".
The window is GitHub's (three acquisition attempts; measured at 15m01s, 15m02s and 16m54s on
this repository), not a timeout set in this repository. That cancel says nothing about the
code, so the report below names it as a capacity miss and fails only on real build failures.

    python3 slim/ci_legs.py matrix   # EVENT, LABELS, ARM_IMAGE -> $GITHUB_OUTPUT include=
    python3 slim/ci_legs.py report   # GH_REPO, RUN_ID -> step summary; exit 1 on a real failure
"""

import argparse
import json
import os
import subprocess
import sys

# GitHub's macos-15 arm64 pool stopped assigning runners to this repo (#122); macos-26 (what
# macos-latest points at) is assigned within minutes. Bundles carry no code compiled for the
# build host's OS: wheels are prebuilt and build_zstd.sh targets macOS 11.
DEFAULT_ARM_IMAGE = "macos-26"
OPT_IN_LABEL = "ci:bundle-macos"
NOT_ACQUIRED = "not acquired by Runner"
DELL_LINUX_X64_RUNNER = ["self-hosted", "Linux", "X64", "forge-pool"]

LEGS = (
    {"target": "win32-x64", "os": "windows-latest"},
    {"target": "win32-arm64", "os": "windows-11-arm"},
    {"target": "darwin-x64", "os": "macos-15-intel"},
    {"target": "darwin-arm64", "os": DEFAULT_ARM_IMAGE},
    {"target": "linux-x64", "os": "ubuntu-latest"},
    {"target": "linux-arm64", "os": "ubuntu-24.04-arm"},
    {"target": "linux-x64-musl", "os": "ubuntu-latest", "container": "alpine:3.22"},
)


def select_legs(event, labels, arm_image, *, use_dell_linux=False):
    """Return (legs, skipped). Unlabelled PRs skip darwin-arm64, and the reason is returned."""
    image = arm_image or DEFAULT_ARM_IMAGE
    legs = []
    for leg in LEGS:
        entry = dict(leg)
        if entry["target"] == "darwin-arm64":
            entry["os"] = image
        elif entry["target"] == "linux-x64" and use_dell_linux:
            entry["os"] = list(DELL_LINUX_X64_RUNNER)
        legs.append(entry)
    if event == "pull_request" and OPT_IN_LABEL not in labels:
        reason = (f"darwin-arm64 not built on this PR: GitHub's macOS arm64 pool often cancels "
                  f"jobs without assigning a runner. Add the {OPT_IN_LABEL} label to build it.")
        return ([leg for leg in legs if leg["target"] != "darwin-arm64"],
                [{"target": "darwin-arm64", "reason": reason}])
    return legs, []


def classify(jobs, annotations, *, check_step_failures=False):
    """Sort finished jobs into failed / not_acquired / superseded. annotations: name -> messages.

    When ``check_step_failures`` is True, a job whose job-level conclusion is ``success``
    (e.g. masked by job-level ``continue-on-error: true`` on a capacity-starved leg) is still
    classified as ``failed`` if any step inside it actually failed or timed out.
    """
    report = {"failed": [], "not_acquired": [], "superseded": []}
    for job in jobs:
        name, conclusion = job["name"], job.get("conclusion")
        never_ran = not job.get("runner_name") and not job.get("steps")
        if conclusion in ("failure", "timed_out"):
            if never_ran and any(NOT_ACQUIRED in msg for msg in annotations.get(name, [])):
                report["not_acquired"].append(name)
            else:
                report["failed"].append(name)
        elif conclusion == "cancelled":
            if not never_ran:
                report["failed"].append(name)
            elif any(NOT_ACQUIRED in msg for msg in annotations.get(name, [])):
                report["not_acquired"].append(name)
            else:
                report["superseded"].append(name)
        elif check_step_failures and conclusion == "success":
            steps = job.get("steps") or []
            if any(step.get("conclusion") in ("failure", "timed_out") for step in steps):
                report["failed"].append(name)
    return report


def _gh(path, jq):
    out = subprocess.run(["gh", "api", "--paginate", path, "--jq", jq],
                         check=True, capture_output=True, text=True, timeout=120).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def _matrix(_argv=()):
    labels = [x for x in os.environ.get("LABELS", "").split(",") if x]
    use_dell = os.environ.get("USE_DELL_LINUX", "").lower() in ("1", "true", "yes")
    legs, skipped = select_legs(
        os.environ.get("EVENT", ""), labels, os.environ.get("ARM_IMAGE", ""),
        use_dell_linux=use_dell,
    )
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write("include=" + json.dumps(legs) + "\n")
    for leg in skipped:
        print(f"::notice title=darwin-arm64 skipped::{leg['reason']}")
    print("bundle legs:", ", ".join(f"{leg['target']}={leg['os']}" for leg in legs))
    return 0


def format_report(report, *, heading="Bundle & verify legs"):
    lines = [f"## {heading}", ""]
    for name in report["not_acquired"]:
        kind = "verify miss" if name.startswith("verify (") else "runner not acquired"
        lines.append(f"- VERIFY MISS (GitHub capacity, no step ran): {name}" if kind == "verify miss"
                     else f"- RUNNER NOT ACQUIRED (GitHub capacity, no step ran): {name}")
    lines += [f"- superseded before start: {n}" for n in report["superseded"]]
    lines += [f"- BUILD FAILURE: {n}" for n in report["failed"]]
    if not any(report.values()):
        lines.append("- every leg ran and passed")
    return lines


def _report(argv=()):
    ap = argparse.ArgumentParser(prog="ci_legs.py report")
    ap.add_argument("--prefix", action="append", default=[],
                    help="Job name prefix to include (repeatable; default: 'bundle (' and 'verify (')")
    ap.add_argument("--heading", default="Bundle & verify legs",
                    help="Markdown heading for the step summary")
    ap.add_argument("--check-step-failures", action="store_true",
                    help="Fail jobs whose steps failed even when job-level continue-on-error masked the conclusion")
    ns = ap.parse_args(list(argv))
    prefixes = tuple(ns.prefix) if ns.prefix else ("bundle (", "verify (")

    repo, run = os.environ["GH_REPO"], os.environ["RUN_ID"]
    jobs = [j for j in _gh(f"repos/{repo}/actions/runs/{run}/jobs?per_page=100", ".jobs[] | tojson")
            if j["name"].startswith(prefixes)]
    annotations = {}
    for j in jobs:
        if j.get("conclusion") in ("cancelled", "failure", "timed_out"):
            annotations[j["name"]] = _gh(f"repos/{repo}/check-runs/{j['id']}/annotations", ".[].message | tojson")
    report = classify(jobs, annotations, check_step_failures=ns.check_step_failures)
    for name in report["not_acquired"]:
        label = "Verify miss (runner not acquired)" if name.startswith("verify (") else "Runner not acquired"
        print(f"::warning title={label}::{name} never got a GitHub-hosted runner "
              "(cancelled with zero steps). This is GitHub capacity, not a build failure.")
    lines = format_report(report, heading=ns.heading)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    sys.exit({"matrix": _matrix, "report": _report}[sys.argv[1]](sys.argv[2:]))
