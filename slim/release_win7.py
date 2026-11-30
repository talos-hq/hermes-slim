"""Stage the exact signed Windows 7 files accepted by the trusted guest workflow."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile

from slim.tests.windows7_receipt import sha256, verify_receipt

GUEST_WORKFLOW = "slim-win7-guest.yml"
SIGNED_CANDIDATE = "hermes-slim-win7-x64-signed-candidate"
GUEST_LOGS = "win7-candidate-logs"


class CandidateMismatch(ValueError):
    """A successfully built candidate cannot satisfy this release's guest gate."""


def github(repository: str, *args: str) -> object:
    options = () if args[0] == "api" else ("--repo", repository)
    result = subprocess.run(
        ["gh", *args, *options], capture_output=True, text=True, check=True, timeout=600,
    )
    return None if args[:2] == ("run", "download") else json.loads(result.stdout)


def trusted_source(run: dict, repository: str, branch: str, commit: str) -> bool:
    return (
        run.get("head_repository", {}).get("full_name") == repository
        and run.get("head_branch") == branch
        and run.get("path") == ".github/workflows/slim-bundle.yml"
        and run.get("event") == "workflow_dispatch"
        and run.get("conclusion") == "success"
        and run.get("head_sha") == commit
    )


def stage_files(candidate: Path, receipt: Path, dist: Path, tag: str) -> None:
    archives = list(candidate.glob("*-win32-x64-win7-candidate.zip"))
    setup = candidate / "Hermes-Setup.exe"
    if len(archives) != 1 or not setup.is_file() or not receipt.is_file():
        raise CandidateMismatch("candidate files or guest receipt are missing")
    archive = archives[0]
    archive_hash = sha256(archive)
    setup_hash = sha256(setup)
    try:
        verify_receipt(receipt, "candidate", {
            "archive_sha256": archive_hash,
            "installed_archive_sha256": archive_hash,
            "setup_sha256": setup_hash,
        })
    except ValueError as error:
        raise CandidateMismatch(str(error)) from error
    with ZipFile(archive) as bundle:
        metadata = json.loads(bundle.read("hermes-slim/BUNDLE.json"))
    if metadata.get("version") != tag:
        raise CandidateMismatch(f"accepted candidate version does not match tag {tag}")
    for payload in (archive, setup):
        if (dist / payload.name).exists() or (dist / f"{payload.name}.sha256").exists():
            raise ValueError(f"release already contains {payload.name} or its checksum")
    for payload, digest in ((archive, archive_hash), (setup, setup_hash)):
        shutil.copyfile(payload, dist / payload.name)
        (dist / f"{payload.name}.sha256").write_text(f"{digest}  {payload.name}\n", encoding="ascii")


def stage_accepted_candidate(repository: str, branch: str, commit: str, dist: Path, tag: str) -> None:
    runs = github(
        repository, "run", "list", "--workflow", GUEST_WORKFLOW, "--branch", branch,
        "--commit", commit, "--event", "workflow_dispatch", "--status", "success",
        "--limit", "50", "--json", "databaseId",
    )
    for guest in runs:
        run_id = str(guest["databaseId"])
        artifacts = github(repository, "api", f"repos/{repository}/actions/runs/{run_id}/artifacts")
        if not any(item["name"] == GUEST_LOGS and not item["expired"] for item in artifacts["artifacts"]):
            continue
        with tempfile.TemporaryDirectory(prefix="win7-release-") as temp:
            work = Path(temp)
            logs, candidate = work / "logs", work / "candidate"
            github(repository, "run", "download", run_id, "--name", GUEST_LOGS, "--dir", str(logs))
            provenance_path = logs / "source-run.json"
            if not provenance_path.is_file():
                continue
            provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
            source = provenance["source_run"]
            if provenance["source_sha"] != commit or not re.fullmatch(r"[0-9]+", source):
                continue
            run = github(repository, "api", f"repos/{repository}/actions/runs/{source}")
            if not trusted_source(run, repository, branch, commit):
                continue
            artifacts = github(repository, "api", f"repos/{repository}/actions/runs/{source}/artifacts")
            if not any(item["name"] == SIGNED_CANDIDATE and not item["expired"] for item in artifacts["artifacts"]):
                continue
            github(repository, "run", "download", source, "--name", SIGNED_CANDIDATE, "--dir", str(candidate))
            try:
                stage_files(candidate, logs / "receipt.json", dist, tag)
            except CandidateMismatch as error:
                print(f"Skipping guest run {run_id}: {error}")
                continue
            print(f"Staged signed Windows 7 files from run {source}, accepted in guest run {run_id}")
            return
    raise SystemExit(f"No passing Windows 7 candidate run for {commit}; stable publication is blocked")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    stage_accepted_candidate(args.repository, args.branch, args.commit, args.dist, args.tag)


if __name__ == "__main__":
    main()
