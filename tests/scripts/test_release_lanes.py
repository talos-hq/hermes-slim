"""The stable release lanes: what a lane set builds, tests, and records in its claim."""
import pytest

from scripts.releases import lanes as lane_set


def test_the_default_and_the_canary_run_every_lane():
    assert lane_set.DEFAULT == set(lane_set.NAMES) == lane_set.CANARY
    assert lane_set.select() == lane_set.DEFAULT
    assert lane_set.select(policy="canary", without=["nix"]) == lane_set.CANARY - {"nix"}
    with pytest.raises(ValueError, match="unknown release policy"):
        lane_set.select(policy="commit")


@pytest.mark.parametrize("kwargs,expected", [
    ({"only": ["docker"]}, {"docker"}),
    ({"only": ["docker"], "with_": ["ci"]}, {"docker", "ci"}),
    ({"without": ["nix", "install-e2e"]}, set(lane_set.DEFAULT) - {"nix", "install-e2e"}),
    ({"only": ["docker"], "with_": ["ci"], "without": ["docker"]}, {"ci"}),
    ({"only": []}, set()),
])
def test_select_edits_the_default_or_replaces_it(kwargs, expected):
    assert lane_set.select(**kwargs) == expected


def test_select_refuses_unknown_and_contradictory_lanes():
    with pytest.raises(ValueError, match="unknown lane intel"):
        lane_set.select(with_=["intel"])
    # The Electron bundle lanes are gone, so a release cannot opt into one.
    for retired in sorted(lane_set.RETIRED):
        with pytest.raises(ValueError, match=f"unknown lane {retired}"):
            lane_set.select(with_=[retired])
    with pytest.raises(ValueError, match="both name ci"):
        lane_set.select(with_=["ci"], without=["ci"])


def test_options_flatten_repeats_and_commas():
    assert lane_set.parse_list(["nix, docker", "ci"]) == ["nix", "docker", "ci"]
    assert lane_set.parse_list(None) is None


def test_every_job_names_real_lanes():
    for job, needs in lane_set.JOB_LANES.items():
        assert needs and needs <= set(lane_set.NAMES), job
    assert lane_set.RETIRED.isdisjoint(lane_set.NAMES)


def test_a_job_runs_only_when_every_lane_it_needs_is_on():
    image_only = lane_set.jobs_to_run(["docker"])
    assert {job for job, runs in image_only.items() if runs} == {"docker", "publish-docker"}
    tests_only = lane_set.jobs_to_run(lane_set.DEFAULT - {"docker"}, policy="canary")
    assert {job for job, runs in tests_only.items() if not runs} == {"docker", "publish-docker"}
    assert all(lane_set.jobs_to_run(lane_set.DEFAULT).values())
    assert not any(lane_set.jobs_to_run([]).values())


def test_flags_round_trip_and_refuse_anything_loose():
    flags = lane_set.flags(["ci", "docker"])
    assert flags["docker"] is True and flags["nix"] is False
    assert set(flags) == set(lane_set.NAMES)
    assert lane_set.from_flags(flags) == {"ci", "docker"}
    for bad in (None, {}, {**flags, "extra": True}, {**flags, "ci": "true"},
                {name: flags[name] for name in flags if name != "ci"}):
        with pytest.raises(ValueError, match="boolean for every lane"):
            lane_set.from_flags(bad)


def test_a_claim_cut_with_the_bundle_lanes_reads_as_the_lanes_that_still_exist():
    """rc.2-v0.22.1 recorded ["docker","windows"]; nothing builds `windows` any more."""
    assert lane_set.claim_lanes({"lanes": ["docker", "windows"]}) == {"docker"}
    assert lane_set.claim_lanes({"lanes": ["docker", "windows"], "lanesRevision": 2}) == {"docker"}
    everything = sorted({*lane_set.NAMES, *lane_set.RETIRED})
    assert lane_set.claim_lanes({"lanes": everything, "lanesRevision": 2}) == set(lane_set.NAMES)
    assert lane_set.claim_lanes(
        {"lanes": sorted(lane_set.NAMES), "lanesRevision": lane_set.LANES_REVISION}) == set(lane_set.NAMES)
    for bad in ({"lanes": ["docker", "ci"]},                    # not sorted
                {"lanes": ["docker", "docker"]},                # repeated
                {"lanes": ["docker", "never-a-lane"]},
                {"lanes": "docker"},
                {"lanes": ["docker"], "lanesRevision": lane_set.LANES_REVISION + 1}):
        with pytest.raises(ValueError, match="invalid"):
            lane_set.claim_lanes(bad)


def test_a_pre_lanes_claim_reads_as_the_lane_set_that_gated_the_same_jobs():
    legacy = {"skipBundles": False, "skipTests": False}
    assert lane_set.claim_lanes(legacy) == lane_set.DEFAULT
    assert lane_set.claim_lanes({**legacy, "includeMacosIntel": False, "includeTermux": True}) == lane_set.DEFAULT
    assert lane_set.claim_lanes({**legacy, "skipTests": True}) == {"docker"}
    assert lane_set.claim_lanes({**legacy, "skipBundles": True}) == lane_set.DEFAULT - {"pm-bundle"}
    with pytest.raises(ValueError, match="invalid"):
        lane_set.claim_lanes({"skipBundles": False})
    with pytest.raises(ValueError, match="invalid"):
        lane_set.claim_lanes({**legacy, "includeTermux": "yes"})


def test_only_a_release_that_builds_the_image_moves_a_channel():
    assert lane_set.moves_channels(lane_set.DEFAULT)
    assert not lane_set.moves_channels(lane_set.DEFAULT - {"docker"})
    assert lane_set.describe(["docker"]).startswith("on: docker; off: ci, nix")
