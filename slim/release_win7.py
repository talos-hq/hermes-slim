"""Stage the exact signed Windows 7 files accepted by the trusted guest workflow."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from zipfile import ZipFile

from slim.tests.windows7_receipt import sha256, verify_receipt

GUEST_WORKFLOW = "slim-win7-guest.yml"
BUNDLE_WORKFLOW_PATH = ".github/workflows/slim-bundle.yml"
SIGNED_CANDIDATE = "hermes-slim-win7-x64-signed-candidate"
GUEST_LOGS = "win7-candidate-logs"


class WorkflowEvent(Enum):
    WORKFLOW_DISPATCH = "workflow_dispatch"


class RunConclusion(Enum):
    SUCCESS = "success"


class ReceiptMode(Enum):
    CANDIDATE = "candidate"


@dataclass(frozen=True)
class WorkflowRun:
    head_repo_full_name: str
    head_branch: str
    path: str
    event: str
    conclusion: str
    head_sha: str

    @classmethod
    def from_github_json(cls, raw: Mapping[str, object]) -> WorkflowRun:
        head_repo = raw.get("head_repository")
        repo_name = str(head_repo.get("full_name") or "") if isinstance(head_repo, Mapping) else ""
        return cls(
            head_repo_full_name=repo_name,
            head_branch=str(raw.get("head_branch") or ""),
            path=str(raw.get("path") or ""),
            event=str(raw.get("event") or ""),
            conclusion=str(raw.get("conclusion") or ""),
            head_sha=str(raw.get("head_sha") or ""),
        )


@dataclass(frozen=True)
class ArtifactSummary:
    name: str
    expired: bool

    @classmethod
    def parse_list(cls, raw: object) -> tuple[ArtifactSummary, ...]:
        if not isinstance(raw, Mapping):
            return ()
        items = raw.get("artifacts")
        if not isinstance(items, list):
            return ()
        return tuple(
            cls(name=str(item.get("name") or ""), expired=bool(item.get("expired")))
            for item in items
            if isinstance(item, Mapping)
        )


@dataclass(frozen=True)
class SourceProvenance:
    source_run: str
    source_sha: str

    @classmethod
    def parse_file(cls, path: Path) -> SourceProvenance:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise ValueError(f"invalid provenance JSON: {path}")
        return cls(source_run=str(raw["source_run"]), source_sha=str(raw["source_sha"]))


@dataclass(frozen=True)
class BundleVersionMeta:
    version: str | None

    @classmethod
    def parse_bytes(cls, raw_bytes: bytes) -> BundleVersionMeta:
        raw = json.loads(raw_bytes)
        if not isinstance(raw, Mapping):
            return cls(version=None)
        ver = raw.get("version")
        return cls(version=str(ver) if ver is not None else None)


@dataclass(frozen=True)
class CandidateEvidence:
    archive_sha256: str
    installed_archive_sha256: str
    setup_sha256: str

    def to_receipt_dict(self) -> dict[str, str]:
        return {
            "archive_sha256": self.archive_sha256,
            "installed_archive_sha256": self.installed_archive_sha256,
            "setup_sha256": self.setup_sha256,
        }


class CandidateMismatch(ValueError):
    """A successfully built candidate cannot satisfy this release's guest gate."""


def github(repository: str, *args: str) -> object:
    options = () if args[0] == "api" else ("--repo", repository)
    result = subprocess.run(
        ["gh", *args, *options],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=600,
    )
    return None if args[:2] == ("run", "download") else json.loads(result.stdout)


def trusted_source(run: WorkflowRun | Mapping[str, object], repository: str, branch: str, commit: str) -> bool:
    parsed = run if isinstance(run, WorkflowRun) else WorkflowRun.from_github_json(run)
    return (
        parsed.head_repo_full_name == repository
        and parsed.head_branch == branch
        and parsed.path == BUNDLE_WORKFLOW_PATH
        and parsed.event == WorkflowEvent.WORKFLOW_DISPATCH.value
        and parsed.conclusion == RunConclusion.SUCCESS.value
        and parsed.head_sha == commit
    )


def _has_active_artifact(raw_artifacts: object, expected_name: str) -> bool:
    return any(
        item.name == expected_name and not item.expired
        for item in ArtifactSummary.parse_list(raw_artifacts)
    )


def stage_files(candidate: Path, receipt: Path, dist: Path, tag: str) -> None:
    archives = list(candidate.glob("*-win32-x64-win7-candidate.zip"))
    setup = candidate / "Hermes-Setup.exe"
    if len(archives) != 1 or not setup.is_file() or not receipt.is_file():
        raise CandidateMismatch("candidate files or guest receipt are missing")
    archive = archives[0]
    archive_hash = sha256(archive)
    setup_hash = sha256(setup)
    evidence = CandidateEvidence(
        archive_sha256=archive_hash,
        installed_archive_sha256=archive_hash,
        setup_sha256=setup_hash,
    )
    try:
        verify_receipt(receipt, ReceiptMode.CANDIDATE.value, evidence.to_receipt_dict())
    except ValueError as error:
        raise CandidateMismatch(str(error)) from error
    with ZipFile(archive) as bundle:
        metadata = BundleVersionMeta.parse_bytes(bundle.read("hermes-slim/BUNDLE.json"))
    if metadata.version != tag:
        raise CandidateMismatch(f"accepted candidate version does not match tag {tag}")
    for payload in (archive, setup):
        if (dist / payload.name).exists() or (dist / f"{payload.name}.sha256").exists():
            raise ValueError(f"release already contains {payload.name} or its checksum")
    for payload, digest in ((archive, archive_hash), (setup, setup_hash)):
        shutil.copyfile(payload, dist / payload.name)
        (dist / f"{payload.name}.sha256").write_text(f"{digest}  {payload.name}\n", encoding="ascii")


def stage_accepted_candidate(repository: str, branch: str, commit: str, dist: Path, tag: str) -> None:
    raw_runs = github(
        repository, "run", "list", "--workflow", GUEST_WORKFLOW, "--branch", branch,
        "--commit", commit, "--event", WorkflowEvent.WORKFLOW_DISPATCH.value, "--status", RunConclusion.SUCCESS.value,
        "--limit", "50", "--json", "databaseId",
    )
    run_ids = [
        str(guest["databaseId"])
        for guest in (raw_runs if isinstance(raw_runs, list) else ())
        if isinstance(guest, Mapping) and "databaseId" in guest
    ]
    for run_id in run_ids:
        artifacts = github(repository, "api", f"repos/{repository}/actions/runs/{run_id}/artifacts")
        if not _has_active_artifact(artifacts, GUEST_LOGS):
            continue
        with tempfile.TemporaryDirectory(prefix="win7-release-") as temp:
            work = Path(temp)
            logs, candidate = work / "logs", work / "candidate"
            github(repository, "run", "download", run_id, "--name", GUEST_LOGS, "--dir", str(logs))
            provenance_path = logs / "source-run.json"
            if not provenance_path.is_file():
                continue
            provenance = SourceProvenance.parse_file(provenance_path)
            if provenance.source_sha != commit or not re.fullmatch(r"[0-9]+", provenance.source_run):
                continue
            raw_run = github(repository, "api", f"repos/{repository}/actions/runs/{provenance.source_run}")
            if not isinstance(raw_run, Mapping) or not trusted_source(raw_run, repository, branch, commit):
                continue
            source_artifacts = github(
                repository, "api", f"repos/{repository}/actions/runs/{provenance.source_run}/artifacts"
            )
            if not _has_active_artifact(source_artifacts, SIGNED_CANDIDATE):
                continue
            github(repository, "run", "download", provenance.source_run, "--name", SIGNED_CANDIDATE, "--dir", str(candidate))
            try:
                stage_files(candidate, logs / "receipt.json", dist, tag)
            except CandidateMismatch as error:
                print(f"Skipping guest run {run_id}: {error}")
                continue
            print(f"Staged signed Windows 7 files from run {provenance.source_run}, accepted in guest run {run_id}")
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
