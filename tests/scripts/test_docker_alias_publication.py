"""Stable and canary share alias publication, with policy checks in their callers."""
from collections import Counter
import subprocess

import pytest

from scripts.releases import docker


DIGEST = "sha256:" + "d" * 64


def test_alias_publication_retries_push_and_each_alias_readback():
    creates, inspections, sleeps = [], Counter(), []

    def run(argv):
        if argv[3] == "create":
            creates.append(argv)
            if len(creates) == 1:
                raise subprocess.CalledProcessError(1, argv)
            return ""
        assert argv[3] == "inspect"
        inspections[argv[4]] += 1
        return DIGEST if inspections[argv[4]] == 2 else "sha256:" + "e" * 64

    docker._publish_aliases(DIGEST, ("stable", "latest"), run=run, sleep=sleeps.append)
    command = ["docker", "buildx", "imagetools", "create",
               "-t", f"{docker.IMAGE}:stable", "-t", f"{docker.IMAGE}:latest", f"{docker.IMAGE}@{DIGEST}"]
    assert creates == [command, command]
    assert inspections == {f"{docker.IMAGE}:stable": 2, f"{docker.IMAGE}:latest": 2}
    assert sleeps == [20, 20, 20]


@pytest.mark.parametrize("policy", ["stable", "canary"])
@pytest.mark.parametrize("failure", ["push", "readback", "inspect"])
def test_both_policies_preserve_retry_exhaustion_and_fail_closed(policy, failure):
    tag = "rc.1-v1.2.3" if policy == "stable" else "canary.20261028T120000Z-v1.2.3"
    calls, sleeps = [], []

    def run(argv):
        calls.append(argv)
        if argv[3] == "create":
            if failure == "push":
                raise subprocess.CalledProcessError(1, argv)
            return ""
        if argv[4] in (f"{docker.IMAGE}:{tag}", f"{docker.IMAGE}:{tag}-desktop"):
            return DIGEST
        if failure == "inspect":
            raise subprocess.CalledProcessError(1, argv)
        return "sha256:" + "e" * 64

    error = docker.DockerReleaseError if failure == "readback" else subprocess.CalledProcessError
    with pytest.raises(error) as raised:
        if policy == "stable":
            docker.promote_stable(tag, DIGEST, "v1.2.3", run=run, sleep=sleeps.append)
        else:
            docker.promote_canary(tag, run=run, sleep=sleeps.append)
    assert [cmd[4] for cmd in calls[:2]] == [f"{docker.IMAGE}:{tag}", f"{docker.IMAGE}:{tag}-desktop"]
    creates = [cmd for cmd in calls if cmd[3] == "create"]
    assert len(creates) == (3 if failure == "push" else 1)
    assert sleeps == ([] if failure == "inspect" else [20, 20])
    if failure == "readback":
        alias = "v1.2.3" if policy == "stable" else "canary"
        assert str(raised.value) == f"Docker {alias} alias read-back mismatch"
        assert len([cmd for cmd in calls[2:] if cmd[3] == "inspect"]) == 3
    if policy == "canary":
        assert all(cmd[4:] == ["-t", f"{docker.IMAGE}:canary", f"{docker.IMAGE}@{DIGEST}"] for cmd in creates)


def test_promote_canary_refuses_rollback_behind_published_canary_before_touching_docker(monkeypatch):
    import subprocess

    from scripts.releases import versioning

    older = "canary.20261027T064100Z-v1.2.3"
    newer = "canary.20261028T064100Z-v1.2.3"
    docker_calls = []

    def fail_if_called(argv):
        docker_calls.append(argv)
        raise AssertionError(f"docker must not run for a stale canary: {argv}")

    monkeypatch.setattr(versioning, "published_canary_tags", lambda repo, run=None: [older, newer])
    with pytest.raises(docker.DockerReleaseError, match="roll Docker canary aliases back"):
        docker.promote_canary(older, run=fail_if_called, repository="o/r")
    assert docker_calls == []

    # A retry of the newest published canary is allowed, and so is the first canary ever.
    for published in ([older, newer], []):
        seen = []

        def run(argv):
            seen.append(argv)
            return "" if argv[3] == "create" else DIGEST

        monkeypatch.setattr(versioning, "published_canary_tags", lambda repo, run=None, tags=published: tags)
        docker.promote_canary(newer, run=run, sleep=lambda _s: None, repository="o/r")
        assert len([cmd for cmd in seen if cmd[3] == "create"]) == 2

    # An unreadable release list fails closed without touching Docker Hub.
    def broken(_repo, run=None):
        raise subprocess.CalledProcessError(1, ["gh", "api"])

    monkeypatch.setattr(versioning, "published_canary_tags", broken)
    with pytest.raises(docker.DockerReleaseError, match="published canaries"):
        docker.promote_canary(newer, run=fail_if_called, repository="o/r")
    assert docker_calls == []


def test_promote_canary_cli_wires_the_repository(monkeypatch):
    received = []
    monkeypatch.setattr(
        docker,
        "promote_canary",
        lambda tag, **kw: received.append((tag, kw)),
    )
    assert docker.main(["promote-canary", "--tag", "canary.20261028T064100Z-v1.2.3", "--repository", "o/r"]) == 0
    assert received == [("canary.20261028T064100Z-v1.2.3", {"repository": "o/r"})]
    with pytest.raises(SystemExit):
        docker.main(["promote-canary", "--tag", "canary.20261028T064100Z-v1.2.3"])
