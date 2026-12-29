"""The release workflow's dependency graph enforces publication ordering."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from scripts.releases import lanes as lane_set

from tests.ci.workflow_expressions import evaluate, gate
from tests.ci.workflow_steps import is_checkout

ROOT = Path(__file__).resolve().parents[2]


def workflow(name):
    return YAML(typ="base").load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))


def direct_needs(jobs, name):
    needs = jobs[name].get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def ancestors(jobs, name):
    seen = set()
    pending = [name]
    while pending:
        needs = jobs[pending.pop()].get("needs", [])
        for item in [needs] if isinstance(needs, str) else needs:
            if item not in seen:
                seen.add(item)
                pending.append(item)
    return seen


def test_admit_can_read_the_claim_draft():
    jobs = workflow("stable-release.yml")["jobs"]
    assert jobs["admit"]["permissions"]["contents"] == "write"


def test_release_reuses_whole_ci_and_docker_before_publication():
    jobs = workflow("stable-release.yml")["jobs"]
    assert jobs["ci"]["uses"] == "./.github/workflows/ci.yaml"
    assert jobs["ci"]["with"]["release"] == "true"
    assert "secrets" not in jobs["ci"]
    assert jobs["docker"]["uses"] == jobs["publish-docker"]["uses"]
    assert jobs["docker"]["with"]["release-phase"] == "test"
    # Every lane starts straight after admit; the acceptance join requires them all.
    required = {"ci", "docker", "nix", "pm-bundle", "windows-live", "install-e2e"}
    for parallel in required:
        assert direct_needs(jobs, parallel) == ["admit"], parallel
    assert required <= ancestors(jobs, "acceptance")
    # No job builds, signs, stages or publishes a desktop bundle.
    assert not [name for name, job in jobs.items() if "desktop-bundled-release" in str(job.get("uses", ""))]
    # publish-docker starts when the docker tests pass; it does not wait for the acceptance join.
    assert jobs["publish-docker"]["needs"] == ["admit", "docker"]
    assert "acceptance" not in ancestors(jobs, "publish-docker")
    assert {"publish-docker", "publication"} <= ancestors(jobs, "complete")
    assert "promote-docker" not in jobs and "publish-bundles" not in jobs
    # The gates must run to judge a failed or skipped prerequisite, not skip with it.
    for name in ("acceptance", "publication", "complete"):
        failed = {need: {"result": "failure"} for need in ancestors(jobs, name)}
        assert gate(jobs[name]["if"], {}, failed), name


LANE_SETS = {
    "default": lane_set.DEFAULT,
    "everything": frozenset(lane_set.NAMES),
    "docker only": lane_set.select(only=["docker"]),
    "no tests": frozenset({"docker"}),
    "nothing": frozenset(),
    # Each lane alone and each lane missing, so no job's condition can borrow another lane's flag.
    **{f"only {name}": frozenset({name}) for name in lane_set.NAMES},
    **{f"everything but {name}": frozenset(lane_set.NAMES) - {name} for name in lane_set.NAMES},
}


@pytest.mark.parametrize("policy", lane_set.POLICIES)
@pytest.mark.parametrize("lanes", LANE_SETS.values(), ids=LANE_SETS)
def test_every_lane_controlled_job_runs_exactly_when_the_lane_table_says(lanes, policy):
    """The workflow's `if` conditions and the gate's expectations describe the same graph."""
    jobs = workflow("stable-release.yml")["jobs"]
    runs = lane_set.jobs_to_run(lanes, policy)
    admit = {"result": "success", "outputs": {"lanes": json.dumps(lane_set.flags(lanes)),
                                              "jobs": json.dumps(runs), "policy": policy}}

    def result(name):
        if name == "admit":
            return admit
        # What the job does under these lanes is what the table says (a job outside it never skips).
        return {"result": "success" if runs.get(name, True) else "skipped",
                "outputs": {"baseline": "published"}}

    for name, wanted in runs.items():
        assert name in jobs, name
        needs = {need: result(need) for need in direct_needs(jobs, name)}
        assert gate(jobs[name].get("if", "true"), {}, needs) == wanted, (name, sorted(lanes))
    # A job that is not lane-controlled never skips with the lanes.
    for name in set(jobs) - set(runs) - {"admit", "acceptance", "publication", "complete"}:
        assert "outputs.jobs" not in str(jobs[name].get("if", "")), name


def test_a_canary_runs_every_stable_job_with_every_lane_and_differs_only_in_publication():
    """canary-release.yml runs this same workflow: nothing to keep in sync. A canary runs exactly
    the jobs a stable release with every lane runs; only what `complete` publishes differs."""
    jobs = workflow("stable-release.yml")["jobs"]
    assert lane_set.CANARY == frozenset(lane_set.NAMES)
    canary = lane_set.jobs_to_run(lane_set.CANARY, "canary")
    assert set(canary) <= set(jobs)
    assert canary == lane_set.jobs_to_run(lane_set.NAMES, "stable")
    assert all(canary.values())
    with pytest.raises(ValueError, match="policy"):
        lane_set.jobs_to_run(lane_set.CANARY, "preview")
    # The run is titled by policy; stable keeps the title the sequencer matches runs by.
    from scripts.releases.stable import claim_run_title
    title = workflow("stable-release.yml")["run-name"]
    prefix, rest = title.split(" release ", 1)
    assert rest == "${{ inputs.tag }}"
    assert evaluate(prefix, {"tag": "rc.1-v1.2.3"}, {}) == "Stable"
    assert evaluate(prefix, {"tag": "canary.20261021T064100Z-v1.2.3"}, {}) == "Canary"
    assert claim_run_title("rc.1-v1.2.3") == "Stable release rc.1-v1.2.3"
    assert claim_run_title("canary.20261021T064100Z-v1.2.3") == "Canary release canary.20261021T064100Z-v1.2.3"


def test_canary_publication_follows_its_claims_green_policy_and_never_touches_stable():
    jobs = workflow("stable-release.yml")["jobs"]
    assert jobs["admit"]["outputs"]["require-green"] == "${{ steps.admit.outputs.require-green }}"
    complete = jobs["complete"]
    assert complete["permissions"]["contents"] == "write"
    steps = complete["steps"]
    aliases = next(step for step in steps if "promote-canary" in step.get("run", ""))
    prerelease = next(step for step in steps if "gh release edit" in step.get("run", ""))
    # The alias guard reads the public canary prereleases, so the publication is its record.
    assert "--repository" in aliases["run"] and aliases["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "--draft=false --prerelease" in prerelease["run"]
    assert prerelease["env"]["RELEASE_TAG"] == "${{ needs.admit.outputs.tag }}"
    assert steps.index(aliases) < steps.index(prerelease)

    def admit_with(green: str, lanes=lane_set.CANARY, policy="canary") -> dict:
        return {"result": "success", "outputs": {
            "jobs": json.dumps(lane_set.jobs_to_run(lanes, policy)), "policy": policy, "require-green": green}}

    pushed = {"result": "success"}
    for step in (aliases, prerelease):
        for green, red_suite_publishes in (("false", True), ("true", False)):
            needs = {"admit": admit_with(green), "publish-docker": pushed}
            # Without require-green a red suite reports in the same run and does not hold the canary
            # back; with it, publication waits for acceptance exactly as a stable release does.
            assert gate(step["if"], {}, {**needs, "acceptance": {"result": "failure"}},
                        job_if=False, failed=True) is red_suite_publishes
            assert gate(step["if"], {}, {**needs, "acceptance": {"result": "success"}}, job_if=False)
            # An image that was not pushed publishes nothing either way.
            for result in ("failure", "skipped", "cancelled"):
                assert not gate(step["if"], {}, {**needs, "publish-docker": {"result": result},
                                                 "acceptance": {"result": "success"}}, job_if=False), result
            assert not gate(step["if"], {}, {**needs, "acceptance": {"result": "success"}},
                            job_if=False, cancelled=True)
        # A stable release never runs the canary publication.
        assert not gate(step["if"], {}, {"admit": admit_with("true", policy="stable"), "publish-docker": pushed,
                                         "acceptance": {"result": "success"}}, job_if=False)
    # A canary whose lanes build no image still becomes public, or the next run would resume it forever.
    imageless = {"admit": admit_with("false", lanes=frozenset({"ci"})), "publish-docker": {"result": "skipped"},
                 "acceptance": {"result": "success"}}
    assert gate(prerelease["if"], {}, imageless, job_if=False)
    assert not gate(aliases["if"], {}, imageless, job_if=False)
    # The stable publication pass (stable/latest aliases) is stable-only.
    canary_needs = {"admit": admit_with("false"), "publish-docker": pushed}
    for step in steps:
        name = step.get("name", "")
        if name.startswith(("Reconcile ordered", "Set up Docker Buildx for ordered", "Log in to Docker Hub for ordered")):
            assert not gate(step["if"], {}, canary_needs, job_if=False), name
            assert gate(step["if"], {}, {"admit": {"result": "success", "outputs": {"policy": "stable"}}},
                        job_if=False), name


def test_lane_inputs_reach_the_workflows_they_configure():
    jobs = workflow("stable-release.yml")["jobs"]
    # The tests the image runs for itself follow their own lane.
    assert jobs["docker"]["with"]["skip-tests"] == "${{ !fromJSON(needs.admit.outputs.lanes)['docker-tests'] }}"
    assert {"lanes", "jobs"} <= set(jobs["admit"]["outputs"])
    for name in ("acceptance", "publication", "complete"):
        gate_step = next(step for step in jobs[name]["steps"]
                         if "scripts.releases.stable gate" in step.get("run", ""))
        lanes = {"RELEASE_NEEDS": "${{ toJSON(needs) }}",
                 "LANES": "${{ needs.admit.outputs.lanes }}",
                 "POLICY": "${{ needs.admit.outputs.policy }}"}
        # acceptance and complete also name the claim so a stable gate can read its waivers
        # (scripts/releases/waiver.py); publication reads none.
        waivers = {"GH_TOKEN": "${{ github.token }}",
                   "RELEASE_CLAIM_TAG": "${{ needs.admit.outputs.claim-tag }}",
                   "RELEASE_COMMIT": "${{ needs.admit.outputs.commit }}"}
        expected = lanes if name == "publication" else {**lanes, **waivers}
        assert gate_step["env"] == expected, name
        if name != "publication":  # the gate lists the run's jobs when a waiver is recorded
            assert jobs[name]["permissions"].get("actions") == "read", name
        gated = gate_step["run"].split(" gate ", 1)[1].split()
        assert set(gated) <= set(direct_needs(jobs, name)), name


def test_admit_emits_the_same_lanes_and_jobs_the_gate_reads(tmp_path):
    from scripts.releases import stable

    output = tmp_path / "output"
    summary = tmp_path / "summary"
    admitted = {"claim_tag": "rc.1-v1.2.3", "claim_object": "a" * 40, "tag": "v1.2.3", "commit": "b" * 40,
                "version": "1.2.3", "attempt": 1, "claim_epoch": 1, "autopublish": False,
                "lanes": lane_set.select(only=["ci", "docker"]), "require_green": True,
                "policy": "stable"}
    env = {"GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_REPOSITORY": "o/r"}
    from unittest import mock
    with mock.patch.object(stable, "check_claim", return_value=admitted), \
            mock.patch.object(stable, "output", return_value=json.dumps(
                {"tagName": "rc.1-v1.2.3", "isDraft": True, "isPrerelease": False, "databaseId": 7})):
        stable.admit(env)
    emitted = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    assert lane_set.from_flags(json.loads(emitted["lanes"])) == admitted["lanes"]
    assert json.loads(emitted["jobs"]) == lane_set.jobs_to_run(admitted["lanes"])
    assert emitted["policy"] == "stable" and emitted["claim-tag"] == "rc.1-v1.2.3"
    assert "on: docker, ci" in summary.read_text(encoding="utf-8")


def test_all_applicable_ci_jobs_are_aggregated():
    jobs = workflow("ci.yaml")["jobs"]
    checks = {name for name, job in jobs.items() if "uses" in job}
    assert checks <= set(jobs["all-checks-pass"]["needs"])
    assert "e2e-desktop" not in jobs
    assert "workflow_call" in workflow("ci.yaml")["on"]


def test_claim_custody_and_final_payload_identity_reach_every_privileged_phase():
    release = workflow("stable-release.yml")
    jobs = release["jobs"]
    # The claim is the one record of the attempt's policy; a dispatch cannot override it.
    inputs = set(release["on"]["workflow_dispatch"]["inputs"])
    assert not {"autopublish", "lanes", "skip-bundles", "skip-tests"}.intersection(inputs)
    assert {"claim-tag", "claim-object", "tag", "commit", "version", "release-id", "release-epoch"} <= \
        set(jobs["admit"]["outputs"])
    for name in ("docker", "nix"):
        assert jobs[name]["with"]["version"] == "${{ needs.admit.outputs.version }}"
    assert "version" not in jobs["pm-bundle"]["with"]
    assert "release-epoch" not in jobs["docker"]["with"]
    assert "release-epoch" not in jobs["nix"]["with"]
    assert "release-epoch" not in jobs["pm-bundle"]["with"]
    assert "release-epoch" not in jobs["publish-docker"]["with"]
    complete = jobs["complete"]["steps"]
    # The final tag and the retarget belong to the publication pass.
    assert not any("Create the final tag" in step.get("name", "") for step in complete)
    assert any(step.get("name", "").startswith("Reconcile ordered") for step in complete)


def test_docker_dev_stamp_checkout_has_release_history():
    build = workflow("docker.yml")["jobs"]["build"]
    checkout = next(step for step in build["steps"] if is_checkout(step))

    assert checkout["with"]["fetch-depth"] == "0"


def test_release_gates_extract_consumer_facing_versions():
    docker = workflow("docker.yml")["jobs"]
    image_check = next(
        step["run"] for step in docker["build"]["steps"]
        if step.get("name") == "Verify release image identity"
    )
    # baseVersion is the stable core: a canary's +canary.<stamp> lives only in displayVersion.
    assert '["baseVersion"]' in image_check and '"${RELEASE_VERSION%%+*}"' in image_check

    nix = workflow("nix.yml")["jobs"]
    nix_check = next(
        step["run"] for step in nix["flake-check"]["steps"]
        if step.get("name") == "Verify release package runtime identity"
    )
    assert '"$package/bin/hermes" --version' in nix_check
    assert "actual != expected" in nix_check
    # A path: flake has no git metadata; without ?rev= the stamp has no commit
    # and the packaged CLI reports "unknown".
    assert 'release-source?rev=$CANDIDATE_COMMIT' in nix_check
    flake_check = next(step["run"] for step in nix["flake-check"]["steps"] if step.get("name") == "nix flake check")
    assert "release-source?rev={1}" in flake_check and "env.CANDIDATE_COMMIT" in flake_check


def test_versioned_docker_images_belong_to_one_attempt():
    # The final vX.Y.Z does not exist until publish; a second attempt pushing
    # under it collides with the first attempt's immutable manifest list.
    jobs = workflow("stable-release.yml")["jobs"]
    for name in ("docker", "publish-docker"):
        assert jobs[name]["with"]["tag"] == "${{ needs.admit.outputs.claim-tag }}"


def test_packaged_stamp_writers_receive_versions_without_rewriting_python_metadata():
    docker_steps = workflow("docker.yml")["jobs"]["build"]["steps"]
    assert not any(step.get("name") == "Stamp release build context" for step in docker_steps)
    write = next(step["run"] for step in docker_steps if step.get("name") == "Write install stamp")
    assert "--base-version" in write and "--display-version" in write

    nix_steps = workflow("nix.yml")["jobs"]["flake-check"]["steps"]
    prepare = next(step["run"] for step in nix_steps if step.get("name") == "Prepare isolated release source")
    assert "scripts/releases/stamping.py" in prepare


def test_publication_reconciler_has_every_recovery_trigger_and_shared_lock():
    stable = workflow("stable-release.yml")
    publication = workflow("stable-release-publication.yml")

    assert publication["concurrency"]["cancel-in-progress"] == "false"
    # A stable run shares the reconciler's lock; a canary run of the same workflow never does.
    group = stable["concurrency"]["group"]
    assert stable["concurrency"]["cancel-in-progress"] == "false"
    assert evaluate(group, {"tag": "rc.1-v1.2.3"}, {}) == "stable-release"
    assert evaluate(group, {"tag": "canary.20261021T064100Z-v1.2.3"}, {}) == "canary-release-pipeline"
    assert {"workflow_dispatch", "workflow_run"} <= set(publication["on"])
    assert publication["on"]["workflow_run"] == {
        "workflows": ["Stable Release"], "types": ["completed"],
    }
    reconcile = publication["jobs"]["reconcile"]
    assert reconcile["environment"] == "release-signing"
    assert publication["permissions"] == {"contents": "write", "actions": "write"}
    # Reconcile after a dispatched run of this repository that did not succeed;
    # a manual dispatch of the reconciler always runs.
    def run_of(**overrides):
        workflow_run = {"conclusion": "failure", "event": "workflow_dispatch",
                        "head_repository": {"full_name": "o/r"}, **overrides}
        return {"event_name": "workflow_run", "repository": "o/r", "run_id": "424242",
                "event": {"workflow_run": workflow_run}}

    from tests.ci import _gha_expr as gha

    pub_group = publication["concurrency"]["group"]
    assert gha.render(pub_group, {"github": {"event_name": "workflow_dispatch", "run_id": "1"}}) == "stable-release"
    assert gha.render(pub_group, {"github": run_of(display_title="Stable release rc.1-v1.2.3")}) == "stable-release"
    # Canary completions (green or red) and skipped workflow_runs must never enter the
    # shared stable-release group where they could cancel a pending stable run or rerun.
    for skipped in (
        {"display_title": "Canary release canary.20261021T064100Z-v1.2.3", "conclusion": "success"},
        {"display_title": "Canary release canary.20261021T064100Z-v1.2.3", "conclusion": "failure"},
        {"display_title": "Stable release rc.1-v1.2.3", "conclusion": "success"},
        {"display_title": "Stable release rc.1-v1.2.3", "event": "push"},
        {"display_title": "Stable release rc.1-v1.2.3", "head_repository": {"full_name": "fork/r"}},
    ):
        assert gha.render(pub_group, {"github": run_of(**skipped)}) == "424242", skipped

    assert gate(reconcile["if"], {}, {}, github=run_of())
    assert gate(reconcile["if"], {}, {}, github={"event_name": "workflow_dispatch"})
    for refused in ({"conclusion": "success"}, {"event": "push"}, {"head_repository": {"full_name": "fork/r"}},
                    # A red canary is a Stable Release run too; it must never be reconciled or rerun.
                    {"display_title": "Canary release canary.20261021T064100Z-v1.2.3"}):
        assert not gate(reconcile["if"], {}, {}, github=run_of(**refused)), refused
    assert gate(reconcile["if"], {}, {}, github=run_of(display_title="Stable release rc.1-v1.2.3"))
    checkout = reconcile["steps"][0]
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert checkout["with"]["persist-credentials"] == "false"
    assert not any(step.get("run", "").startswith("sleep ") for step in reconcile["steps"])


def test_docker_recovery_refuses_to_replace_a_divergent_version_tag(tmp_path):
    publish = workflow("docker.yml")["jobs"]["release-publish-manifest"]
    step = next(item for item in publish["steps"] if item.get("name") == "Create both immutable versioned manifest lists")
    digest_dir = tmp_path / "digests"
    digest_dir.mkdir()
    for variant in ("slim", "desktop"):
        for arch, digest in (("amd64", "a" * 64), ("arm64", "b" * 64)):
            artifact = digest_dir / f"docker-publish-digest-{variant}-{arch}-0.21.5"
            artifact.mkdir()
            (artifact / f"{arch}.digest").write_text(f"sha256:{digest}\n", encoding="utf-8")

    marker = tmp_path / "create-called"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    # The fake runs under this interpreter: a ``python3`` shebang finds no interpreter (or the
    # Store stub) on Windows. Paths reach bash in POSIX form; it eats backslashes.
    fake = bindir / "docker.py"
    fake.write_text(
        "import json, os, pathlib, sys\n"
        "if 'create' in sys.argv:\n"
        "    pathlib.Path(os.environ['CREATE_MARKER']).write_text('called')\n"
        "    raise SystemExit(0)\n"
        "print(json.dumps({'manifests': [{'digest': 'sha256:' + 'c' * 64}]}))\n",
        encoding="utf-8",
    )
    docker = bindir / "docker"
    docker.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "{fake.as_posix()}" "$@"\n',
                      encoding="utf-8", newline="\n")
    docker.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c",
         # Relative to cwd: the step's ``cd /tmp/digests`` is unquoted, so an absolute temp path
         # with a space (a Windows profile like C:/Users/Jane Doe) would split.
         step["run"].replace("/tmp/digests", "digests")], cwd=tmp_path,
        env={**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
             "IMAGE_NAME": "owner/repo", "RELEASE_TAG": "0.21.5",
             "CREATE_MARKER": str(marker)},
        capture_output=True, text=True, encoding="utf-8",
        check=False,
    )
    assert result.returncode != 0
    assert "versioned Docker manifest differs" in result.stderr
    assert not marker.exists()


def test_every_run_step_receives_the_variables_it_reads():
    """A run step reading $VAR it was never given gets an empty string: rc.14-v0.21.7 passed
    every build and gate, then 'complete' died rendering the builds table without
    CLOUDFLARE_R2_PUBLIC_URL or RELEASE_CLAIM_TAG."""
    import re

    runner = {"GITHUB_REPOSITORY", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GITHUB_ENV", "GITHUB_SHA",
              "GITHUB_RUN_ID", "GITHUB_WORKSPACE", "RUNNER_TEMP", "HOME", "PATH"}
    for name, job in workflow("stable-release.yml")["jobs"].items():
        given = set(job.get("env") or {})
        for step in job.get("steps", []):
            used = set(re.findall(r"\$\{?([A-Z][A-Z0-9_]+)", step.get("run", ""))) - runner
            missing = used - given - set(step.get("env") or {})
            assert not missing, f"{name} / {step.get('name') or step['run'][:40]}: {sorted(missing)}"


def test_docker_alias_steps_use_docker_driver_buildx_not_blacksmith_builder():
    """Docker Hub imagetools steps must use docker/setup-buildx-action with driver: docker:
    useblacksmith/setup-docker-builder breaks Docker Hub manifest list commits (and a commit SHA
    in buildx-version 404s its release download on every run)."""
    alias_steps = [
        ("stable-release.yml", step)
        for step in workflow("stable-release.yml")["jobs"]["complete"]["steps"]
        if "Buildx" in step.get("name", "")
    ] + [
        ("stable-release-publication.yml", step)
        for step in workflow("stable-release-publication.yml")["jobs"]["reconcile"]["steps"]
        if "Buildx" in step.get("name", "")
    ]
    assert len(alias_steps) == 3
    for wf, step in alias_steps:
        uses = step.get("uses", "")
        assert uses.startswith("docker/setup-buildx-action@"), f"{wf}: {step.get('name')} uses {uses}"
        assert (step.get("with") or {}).get("driver") == "docker", f"{wf}: {step.get('name')} missing driver: docker"
        assert "buildx-version" not in (step.get("with") or {}), f"{wf}: {step.get('name')} sets buildx-version"
    canary_promote = next(
        step for step in workflow("stable-release.yml")["jobs"]["complete"]["steps"]
        if step.get("name") == "Point the canary Docker aliases at this canary"
    )
    assert "--repository" in canary_promote["run"] and "--public-base" not in canary_promote["run"]


def test_sandbox_image_ignores_canary_completions_of_stable_release():
    """Canaries run Stable Release too; sandbox-image.yml must only rebuild on green stable runs,
    never on Canary release completions (whose merge step would reject the canary title anyway)."""
    build_if = workflow("sandbox-image.yml")["jobs"]["build"]["if"]
    base = {
        "event_name": "workflow_run",
        "repository": "NousResearch/hermes-agent",
        "event": {
            "workflow_run": {
                "conclusion": "success",
                "head_repository": {"full_name": "NousResearch/hermes-agent"},
                "display_title": "Stable release rc.1-v0.23.3",
            }
        },
    }
    assert gate(build_if, {}, {}, github=base)
    canary_run = {
        **base,
        "event": {
            "workflow_run": {
                **base["event"]["workflow_run"],
                "display_title": "Canary release canary.20261120T064100Z-v0.23.3",
            }
        },
    }
    assert not gate(build_if, {}, {}, github=canary_run)


def test_only_test_jobs_that_nothing_but_the_gates_consumes_are_waivable():
    """``release.py waive`` excuses a red only where no build, staging or publication job needs it."""
    from scripts.releases import waiver

    jobs = workflow("stable-release.yml")["jobs"]
    gates = {name for name, job in jobs.items() if job.get("name") in waiver.GATES}
    assert len(gates) == len(waiver.GATES)
    for job_id, shown in waiver.WAIVABLE.items():
        # GitHub prefixes a caller's jobs with its name, or its id when it has none.
        assert jobs[job_id].get("name", job_id) == shown.name, job_id
        assert lane_set.JOB_LANES[job_id] & lane_set._TEST_LANES, job_id
        dependents = {name for name in jobs if job_id in direct_needs(jobs, name)}
        assert dependents <= gates | {"track-canary-red"}, (job_id, dependents - gates)



def test_every_release_gate_step_has_the_yaml_reader_a_waiver_needs():
    """A gate reads waivers against the workflow graph (YAML); the release interpreter is bare."""
    steps = [step.get("run", "") for job in workflow("stable-release.yml")["jobs"].values()
             for step in job.get("steps", [])]
    gates = [run for run in steps if "-m scripts.releases.stable gate" in run]
    assert len(gates) >= 3
    assert all("scripts.ci.python_packages ruamel.yaml==" in run for run in gates), gates
