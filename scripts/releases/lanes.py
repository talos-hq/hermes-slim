"""The stable release lanes, defined once.

A stable release is a set of lanes. A build lane produces something users get
(a package or an image); a test lane is a suite that gates the release. The
claim records the set, ``admit`` turns it into one flag per lane and one run
flag per workflow job, and every gate judges each job against that same set.

``release.py release`` starts from DEFAULT and edits it with ``--only``, ``--with`` and ``--without``.

The Electron desktop bundles are gone (the desktop app is the native ``apps/desktop-native``
binary, built from source), and with them every lane that built, smoked, upgraded or published
one, plus the Termux package and the commit builds that rode the same workflow. RETIRED keeps
those lane names readable in the claims and receipts already on the remote.

Lanes are independent switches; a job runs only when every lane it needs is on (JOB_LANES).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping


@dataclass(frozen=True)
class Lane:
    name: str
    default: bool
    doc: str


LANES = (
    Lane("docker", True, "build and publish the Docker image"),
    Lane("ci", True, "the full CI pipeline"),
    Lane("nix", True, "Nix checks"),
    Lane("docker-tests", True, "tests of the Docker image before it is published"),
    Lane("pm-bundle", True, "PM bundle acceptance"),
    Lane("windows-live", True, "Windows live venv E2E"),
    Lane("install-e2e", True, "install and update E2E"),
)
NAMES = tuple(lane.name for lane in LANES)
DEFAULT = frozenset(lane.name for lane in LANES if lane.default)
# A canary is a run of the stable pipeline with every lane on. It differs from a stable release
# only in policy: where `complete` publishes. CANARY is the base a canary claim starts from;
# --only/--with/--without narrow it exactly as they do DEFAULT for a stable claim.
CANARY = frozenset(NAMES)

# Lanes of the retired Electron bundle pipeline. A claim or receipt cut while they existed still
# names them; they read as off, never as an error, for as long as those tags stay on the remote.
RETIRED = frozenset({"windows", "windows-store", "macos-arm64", "termux", "linux", "smoke", "upgrade",
                     "bootstrap-version", "termux-checks"})

# Each stable-release.yml job and the lanes that must all be on for it to run. A job named here
# reports `skipped` when one is off and `success` otherwise; a job not named never skips.
JOB_LANES: dict[str, frozenset[str]] = {name: frozenset(needs) for name, needs in {
    "ci": ("ci",),
    "nix": ("nix",),
    "docker": ("docker",),
    "publish-docker": ("docker",),
    "pm-bundle": ("pm-bundle",),
    "windows-live": ("windows-live",),
    "install-e2e": ("install-e2e",),
}.items()}

# The release policies stable-release.yml runs. A stable release publishes its GitHub release and
# moves the stable/latest Docker aliases; a canary moves the canary aliases and publishes its
# GitHub prerelease.
POLICIES = ("stable", "canary")
POLICY_BASE = {"stable": DEFAULT, "canary": CANARY}
LEFT_OUT = {
    "docker": "the Docker image keeps its previous stable tag",
}


def select(*, only: Iterable[str] | None = None, with_: Iterable[str] = (),
           without: Iterable[str] = (), policy: str = "stable") -> frozenset[str]:
    """The lane set a claim asks for. ``only`` replaces the policy's base (POLICY_BASE)."""
    if policy not in POLICIES:
        raise ValueError(f"unknown release policy {policy!r}")
    base, added, removed = (_known(group) for group in (POLICY_BASE[policy] if only is None else only,
                                                         with_, without))
    if added & removed:
        raise ValueError(f"--with and --without both name {', '.join(sorted(added & removed))}")
    return frozenset((base | added) - removed)


def _known(names: Iterable[str]) -> frozenset[str]:
    names = frozenset(names)
    unknown = names - set(NAMES)
    if unknown:
        raise ValueError(f"unknown lane {', '.join(sorted(unknown))}; lanes are {', '.join(NAMES)}")
    return names


def parse_list(values: Iterable[str] | None) -> list[str] | None:
    """Flatten repeated comma-separated option values; None when the option was not given."""
    if values is None:
        return None
    return [name.strip() for value in values for name in value.split(",") if name.strip()]


def flags(lanes: Iterable[str]) -> dict[str, bool]:
    """One flag per lane: what ``admit`` hands the workflow."""
    on = frozenset(lanes)
    return {name: name in on for name in NAMES}


def from_flags(raw: object) -> frozenset[str]:
    """The lane set of a ``flags`` mapping; refuses anything but a boolean for every lane."""
    if not isinstance(raw, Mapping) or set(raw) != set(NAMES) \
            or any(not isinstance(value, bool) for value in raw.values()):
        raise ValueError("lanes must be a boolean for every lane")
    return frozenset(name for name in NAMES if raw[name])


def jobs_to_run(lanes: Iterable[str], policy: str = "stable") -> dict[str, bool]:
    """Whether each lane-controlled job runs. Every ``if`` in the workflow reads this."""
    if policy not in POLICIES:
        raise ValueError(f"unknown release policy {policy!r}")
    on = frozenset(lanes)
    return {job: needs <= on for job, needs in JOB_LANES.items()}


def moves_channels(lanes: Iterable[str]) -> bool:
    """Whether publication moves a channel head. A release that moves none is finished once public."""
    return "docker" in frozenset(lanes)


# Claims record `lanesRevision` next to `lanes`. Revision 2 split the Store bundle out of "windows";
# both lanes are retired, so the revision is now only validated, and revision 3 marks claims cut
# after the Electron bundle lanes were removed.
LANES_REVISION = 3
_KNOWN_REVISIONS = (1, 2, LANES_REVISION)
_LEGACY_OPTIONAL = ("includeMacosIntel", "includeTermux")
_LEGACY_BUNDLE_LANES = frozenset({"pm-bundle"})
_TEST_LANES = frozenset({"ci", "nix", "docker-tests", "pm-bundle", "windows-live", "install-e2e"})


def claim_lanes(metadata: Mapping) -> frozenset[str]:
    """The lanes a claim message records.

    Claims cut before lanes existed carry ``skipBundles``, ``skipTests`` and
    (later) ``includeMacosIntel`` / ``includeTermux`` instead of ``lanes``. They
    stay readable for as long as their tags do: each translates to the lane set
    that gated the same jobs. A RETIRED lane a claim names is dropped: nothing
    builds it any more.
    """
    if "lanes" in metadata:
        lanes = metadata["lanes"]
        if (not isinstance(lanes, list) or any(not isinstance(name, str) for name in lanes)
                or lanes != sorted(set(lanes))):
            raise ValueError("Stable claim metadata is invalid")
        if metadata.get("lanesRevision", 1) not in _KNOWN_REVISIONS:
            raise ValueError("Stable claim metadata is invalid")
        try:
            return _known(frozenset(lanes) - RETIRED)
        except ValueError as error:
            raise ValueError("Stable claim metadata is invalid") from error
    if any(not isinstance(metadata.get(key), bool)
           for key in ("skipBundles", "skipTests", *(k for k in _LEGACY_OPTIONAL if k in metadata))):
        raise ValueError("Stable claim metadata is invalid")
    lanes = set(DEFAULT)
    if metadata["skipBundles"]:
        lanes -= _LEGACY_BUNDLE_LANES
    if metadata["skipTests"]:
        lanes -= _TEST_LANES
    return frozenset(lanes)


def describe(lanes: Iterable[str]) -> str:
    on = frozenset(lanes)
    off = [name for name in NAMES if name not in on]
    return f"on: {', '.join(name for name in NAMES if name in on) or 'none'}; off: {', '.join(off) or 'none'}"
