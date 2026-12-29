# Stable release admission and promotion

`Stable Release` is the release gate. A successful builder alone is not a
stable release. Stable releases use attempt refs as locks and final tags as
publish receipts; neither tag is a workflow trigger. Canary builds have their
own scheduled workflow.

The committed project version is always `0.0.0`. Release jobs derive the payload
version from the admitted ref and stamp isolated build trees. Do not bump version
files on `main`.

No release builds a desktop app bundle. The Electron bundles (MSIX, DMG,
AppImage), their update feeds, the Store submission, commit and channel builds
and the Termux APT publication were removed with the Electron app. The desktop
app is the native `apps/desktop-native`; nothing packages or publishes it yet.

## Order

1. Refresh `origin/main` and the remote attempt and marker refs (`rc.*` and
   `abandoned-rc.*`). Derive the next SemVer from the published release family
   seeded at `0.21.5` (the last legacy CalVer release, v2026.9.24) alone: the newer of the protected R2 stable head and the
   newest published non-prerelease GitHub release with a `vX.Y.Z` tag. Releases
   now move only the second. Attempts do not move the
   version line. A cut whose next version already has a final `vX.Y.Z` tag is
   refused until that publication finishes.
2. Push an annotated `rc.<N>-vX.Y.Z` attempt ref atomically, create one
   non-prerelease GitHub draft on it, and dispatch `Stable Release` from the
   default branch with that ref as its `tag` input. The attempt number comes from the existing attempt refs of that version.
   The claim message binds its commit, attempt number, autopublish policy,
   lane set (see [Lanes](#lanes)), and
   one monotonically allocated epoch. That epoch is the release date and native
   packaging clock for every matrix leg and retry. One outstanding attempt, of
   any version, blocks a new `release`.
3. Admit the exact remote annotated tag-object SHA, its peeled commit, and that
   commit's ancestry on `origin/main`. The run itself must be the default-branch
   dispatch of `Stable Release`. Its workflows and release scripts come from
   `main`, so its Actions caches share one scope across attempts. `GITHUB_SHA` is
   `main`'s tip, never the commit under test. Every lane that tests or builds the
   payload is passed the admitted commit, and the commit-threading lint in
   `tests/ci/test_stable_release_commit_threading.py` enforces that.
4. Run the lanes the claim records: by default the whole source, Docker, Nix,
   PM bundle, Windows live and install/update graph.
5. Push the immutable versioned Docker image from the tested bytes, as soon as
   its own tests pass, tagged by the attempt ref. Do not move `stable` or
   `latest` aliases yet and do not rebuild for publication.
6. Create the annotated final `vMAJOR.MINOR.PATCH` receipt at publish, not at
   green. It binds the winning attempt's ref, object, commit, Docker manifest
   digest, and autopublish policy. `candidateManifestSha256` is always `null`
   now; a receipt cut while bundles were built still carries its digest.
7. The stable publication controller resolves releases oldest first. It creates
   `vX.Y.Z`, retargets the still-draft release onto it, strips the warning
   blocks, makes the release public as the last call, then verifies and promotes
   the receipt-bound Docker digest to `stable` and `latest`.

A sole green draft waits unless its claim selected autopublish. A later green
claim flushes all contiguous earlier green drafts in order. An older running claim
blocks newer publication. A burned attempt is skipped, and its version is cut
again after `abandon`. Failed, cancelled, missing, and unexpectedly skipped
requirements remain red.

Docker Hub and GitHub do not support one cross-service transaction. The
controller is therefore idempotent: after a partial failure, run it again and
let every mutation verify its current state before continuing. The final tag is
the custody receipt. Never rebuild or replace accepted bytes to repair a
pointer. Only the publication controller promotes stable; repair a partial
stable publication by running Stable Release Publication again. A rerun repeats
only an unfinished advance (a Docker alias still behind).

## Run, publish, or abandon a stable release

Start from an exact commit already on remote `main`:

```sh
python scripts/release.py release --commit "$(git rev-parse origin/main)" --bump patch --remote origin
```

`--bump` defaults to `patch`; pass `minor` or `major` only when that change is
intentional. The selected commit must descend from the newest published
`vX.Y.Z`. With no published tag, any commit already on remote `main` is
accepted. An abandoned attempt puts no constraint on the next cut; it was often
abandoned because its commit is bad. `release` also refuses while any attempt,
of any version, is outstanding. The refusal prints the attempt's workflow run
URL, the `abandon` command, and the rerun command before it raises. In an
interactive terminal it then asks `Abandon <ref> and cut a new attempt? [y/N]`;
`y` abandons the attempt and cuts the next one, and the default is no. Anywhere
stdin or stdout is not a terminal it raises without asking.

The attempt ref is a public lock, not a SemVer prerelease. It reads
`rc.1-v0.21.5`, not `v0.21.5-rc.1`. The package version stays plain `0.21.5`.
`parse_attempt_ref` in `scripts/releases/versioning.py` is the one grammar for
the shape.

The draft body carries a fenced warning block at the top and at the bottom: do
not publish the release from the GitHub UI. Publishing it by hand skips the
`vX.Y.Z` receipt tag and the Docker aliases. Published releases are immutable, so a hand-published release cannot
be fixed afterwards, and it blocks the pipeline: the attempt then has neither a
marker ref nor a final tag, so `release` refuses it as outstanding and
`abandon` refuses it because it is published. The publication pass strips both
fenced blocks while the release is still a draft.

Add `--autopublish` to publish immediately when the claim becomes the oldest
green release. Without it, the release stays a draft until an explicit publish
or a later green claim forces ordered resolution.

### Lanes

A stable release is a set of lanes. A build lane produces something users get;
a test lane is a suite that gates the release. `release` starts from the
default set and edits it:

```sh
# The default: every lane
python scripts/release.py release --commit "$(git rev-parse origin/main)" --remote origin
# Only the Docker image and the source CI
python scripts/release.py release --commit "$(git rev-parse origin/main)" --only docker,ci --remote origin
# Everything except the install/update E2E
python scripts/release.py release --commit "$(git rev-parse origin/main)" --without install-e2e --remote origin
```

`--only` replaces the default set, `--with` adds lanes and `--without`
removes them. Each takes comma-separated names and can repeat. `release --help`
lists every lane.

| Lane | Default | What it controls |
|---|---|---|
| `docker` | on | build and publish the Docker image |
| `ci`, `nix`, `docker-tests`, `pm-bundle`, `windows-live`, `install-e2e` | on | the standalone suites |

Lanes are independent switches. A job runs only when every lane it needs is on
(`JOB_LANES` in `scripts/releases/lanes.py`), so a test lane for something that
is not built does nothing: `docker-tests` with `docker` off runs no image test.

The lane set is written into the claim message (`"lanes": [...]`), never passed
as a workflow input. `admit` reads it from the claim and emits two outputs:
`lanes` (one flag per lane) and `jobs` (one run flag per lane-controlled job).
Every such job's `if` reads its own `jobs` entry, so the lane table is the only
place that says what runs. A recovery rerun cannot change it. To change a lane,
`abandon` the attempt and cut again.

The gates stay strict. `scripts.releases.stable gate` reads the lanes and
requires each job they remove to report `skipped`, and every other gated job to
report `success`. A job that ran although a lane removes it also blocks the
release. A claim cut before lanes existed (`skipBundles`, `skipTests`,
`includeMacosIntel`, `includeTermux`) reads as the lane set that gated the same
jobs. A claim that names a lane retired with the Electron bundles (`windows`,
`windows-store`, `macos-arm64`, `termux`, `termux-checks`, `linux`, `smoke`,
`upgrade`, `bootstrap-version`) still reads: `RETIRED` in
`scripts/releases/lanes.py` drops those names, so an attempt cut before the
removal can still be resolved, published or abandoned.

What a release publishes follows what it built:

- **Docker.** With `docker` off no image is built or promoted, and the final
  tag records `dockerManifestDigest: null`.
- **Source checkouts** of the official repository on `stable`, their default
  channel, follow GitHub's latest published `vX.Y.Z` release
  (`_resolve_stable` in `hermes_cli/source_releases.py`), so every published
  release moves them, whatever its lanes.
- **Finished.** A release that moves Docker is finished when the `stable` alias
  carries the digest its final tag binds. One that moves no channel is finished
  once it is public. The sequencer uses these markers to decide which releases
  still need their publication pass.

The claim push is the atomic version lock. Two callers may derive the same next
version, but only one push wins; the loser reports the winning tagger, time, and
commit. A rejected or abandoned claim remains spent. To publish or abandon:

```sh
python scripts/release.py publish --version 0.21.5 --remote origin
python scripts/release.py abandon --version 0.21.5 --remote origin
```

`publish` performs a synchronous supersession preflight, then dispatches the same
ordered controller used by automatic recovery. It refuses a known burned version
below a newer published release. `abandon` force-cancels the attempt's
in-progress `Stable Release` runs, deletes the draft when one exists,
writes an `abandoned-rc.<N>-vX.Y.Z` marker ref, and keeps the attempt ref. The
marker is the record of abandonment; the attempt ref is never deleted. The
version is not spent, so the next cut is `rc.<N+1>-vX.Y.Z`.

Do not manually dispatch `Stable Release` with a final tag. Recovery keeps the
original claim ref, object SHA, commit, draft database ID, autopublish policy,
and skip flags.

## Failure and recovery

When a stable run fails, its completion event starts `Stable Release
Publication`, which at once reruns only the failed jobs in the same GitHub
Actions run. There is no backoff and no schedule. The pass applies only the
oldest unresolved retry, because GitHub keeps only one pending run in the shared
stable-release concurrency group. The rerun waits in that group until the pass
ends. At most two retries are admitted (run attempts 2 and 3). After attempt 3
fails, the claim is burned and the sequencer may resolve later claims. A lost
retry request, or a crash between publication mutations, is recovered by the
next failure event or by dispatching `Stable Release Publication` by hand.

Every source install/update E2E leg also retries itself once inside its own job
(`tests/install/e2e-assets/leg_retry.py`) when a network or service fault failed
it: the failing phase's last lines must match
`scripts/build/transient-failures.json` (the definition the desktop build's own
download retries use). Such a leg reruns all of its phases from a clean workroot,
and a leg that passes on that retry is flagged `FLAKY` in its log and step
summary. Any other failure fails at once, its log saying why it was not retried:
a retry of a deterministic red only doubles the time to it. A known failure
(`tests/install/KNOWN_FAILURES.md`) is never retried.

### Waive a flaky test

A red test job blocks `publish` even after every build passed, and nothing after
`All release acceptance checks pass` runs on a red attempt (the Docker push,
the final gate). When a maintainer has read the log and judges a
test red a flake, they can record a waiver once the run has finished. First
list the exact names of the jobs that failed in the run's latest attempt
(a waiver must quote them byte for byte; GitHub writes `->` in matrix names):

```bash
gh run view <run-id> --repo NousResearch/hermes-agent --json jobs \
  --jq '.jobs[] | select(.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "cancelled") | .name'
```

Then waive each failed test leg by that name:

```bash
python scripts/release.py waive --version 0.23.6 --remote origin \
  --job 'Install and update E2E / windows: installer-script -> hermes-update (v0.23.5 -> HEAD) / e2e' \
  --reason 'runner disk blip during npm ci; passed on rc.2'
```

`waive` refuses unless the version's outstanding attempt has a finished, red run,
and unless every `--job` is the exact name of a job that failed in that run's
latest attempt and is an executed test leg of a test caller: `Full CI pipeline`,
`nix`, `pm-bundle`, `windows-live` or `Install and update E2E`. Which jobs under a caller are legs comes
from the workflow graph of the checkout (`scripts/releases/workflow_jobs.py`), not
from their names: a leg is a real job (not a `uses:` call) that no job in its own
workflow file lists in `needs`, except aggregators, the jobs whose `if:` holds
`always()`. A job anything else waits on (`Install and update E2E / Pick release
tags`, `/ Expand combinations`, `Full CI pipeline / Python tests /
e2e-upgrade-plan`, `termux-checks / Detect R2 credentials`) is never waivable, and
a red one keeps its caller blocking: a matrix that never expanded tested nothing.
A job name the graph cannot place on exactly one workflow job blocks too. An
aggregator (`Install and update E2E / Source matrix gate`, `/ Result chart`,
`Full CI pipeline / All required checks pass (v2)`) is never named, and its
red is excused only while every other red under the caller is a waived leg, at
least one waived leg is red, and, for `Install and update E2E`, Linux, macOS
and Windows each still have a source leg that passed (the source gate's
executed-coverage rule: waiving the only leg an OS ran leaves that OS untested,
so it stays blocked). `waive` also refuses until the waiver names every failed
leg of each caller it touches. Docker (its tests run inside the build caller
that `publish-docker` needs) is never waivable, nor are the summary gates. It then writes the annotated tag
`waived-rc.<N>-vX.Y.Z-<k>` on the attempt's commit, a permanent public record
naming the run, its attempt, the jobs, the reason and the GitHub login that
waived them, and runs `gh run rerun <run> --failed`.

In that rerun, the acceptance and final gates read the attempt's waivers for
their own run ID and list the run's jobs. A red test caller reads as passed
only on that positive evidence: a failed job is listed under it and every one
is a waived leg (or its gate, red because of them), whether the waived leg's
rerun fails again or passes. A red caller with no failed job listed under it,
a job with an unknown conclusion, or a listing the API cannot serve blocks.
Every other job is judged as before, and a run with no red test job reads no
waiver at all. The rest of the graph (staging, publication, the final gate)
runs, and `publish` proceeds as usual. A waived leg that fails its rerun still
leaves the workflow run's conclusion `failure`; the sequencer then reads that
run's latest-attempt jobs and treats it as green only when `Stable release is
green` passed, the listing shows at least one red, and every red belongs to a
test caller the same rule clears (any other red, a summary gate included,
keeps it red). A rerun after attempt 3 is attempt 4, which the sequencer
accepts the same way. `publish` opens the release notes with one line per
waived job: `Published with waived test: <job> (<reason>, waived by @<login>)`.
A waiver cannot help a build, staging or Docker red, and a code fix still needs
a new attempt, because a rerun executes the claim's code.

Two limits of the record itself. `waivedBy` is the `gh` login of whoever ran
`waive`, as that machine recorded it; the gate trusts the tag, so it is not
independent proof of who authorized the waiver. And anyone with tag push access
can push a `waived-rc.*` tag: do not rely on waivers for release approval until
the tag ruleset below covers `refs/tags/waived-rc.*`.

A newly pushed claim with no observed workflow run remains unresolved for one
hour. This grace window covers the non-atomic draft and dispatch steps. After the
hour, a still-unstarted claim is derived as burned. No claim is burned during the
normal creation window.

Docker publication pushes one immutable versioned manifest tagged by the
attempt ref as soon as its tests pass. Publication promotes that digest
registry-side, so it does not depend on a rebuild. If a final-tag digest,
versioned Docker tag, or read-back differs, stop and recover rather than
replacing the accepted bytes.

The draft stays on the attempt ref until publish. Deleting it is `abandon`, and
it does not burn the version. The annotated final tag binds the GitHub release
database ID admitted with the claim. Publish edits the release only while it is
still a draft: it creates `vX.Y.Z`, retargets the release onto it, strips the
warning blocks from the body, and reads the tag and body back. Making the
release public is the last call. Published releases are immutable, so nothing
can retarget or re-tag one afterwards.

Nothing points a client at an attempt until publish: the Docker aliases move
only in the publication pass.

## Tag namespaces and receipts

Before relying on attempt refs as locks, apply a repository ruleset for
`refs/tags/v*`, `refs/tags/rc.*`, `refs/tags/abandoned-rc.*` and
`refs/tags/waived-rc.*` that restricts
creation to organization administrators and the release integration and blocks
update and deletion. The ruleset is not applied yet; until an admin applies it,
these locks are honor-system — anyone with push access can delete a marker ref
or move a receipt tag. Attempt refs, marker refs, and final tags are immutable.
Receipt tags do not create GitHub releases and do not trigger workflows.

A canary tag is `canary.<YYYYMMDDTHHMMSSZ>-v<stable>`, the same claim shape as
a stable `rc.N-v<stable>`, so nothing that lists `v*` release tags mistakes it for
a release. The tag is the canary's identity everywhere: its GitHub prerelease,
the tag stamped into its builds and its Docker image tag. The version it names
is `<stable>+canary.<stamp>`; build metadata intentionally makes it SemVer-equal
to its stable core.

Pull requests and pushes to `main` run no E2E suite. Each daily `Canary Release`
dispatches `Stable Release` with the canary claim tag, running full CI with
`release: true`, install/update E2E, and Windows live E2E directly inside the
canary pipeline so an E2E regression shows up within a day of landing rather than
at the next stable claim. Scheduled runs pass `--no-require-green` so a red suite
reports without blocking canary publication once the image is pushed, and
`stable-release.yml`'s `track-canary-red` job keeps one
`install-e2e-red` issue open while the latest canary run is red (`install-e2e-red.yml`
remains available for manual dry-run preview/replay).

## Canary

`release.py --canary` claims `canary.<UTC stamp>-v<stable>` on `main`, drafts a
GitHub prerelease and dispatches `Stable Release` with that tag. The run is the
stable job graph under the canary policy: its final job moves the `:canary`
Docker aliases and makes the prerelease public once the image is pushed, and,
with `--require-green` (the manual default), only after every suite passed. A
public canary prerelease is the record that a canary published:
`release.py --canary` resumes an unpublished one, and the alias promotion
refuses to roll back behind a newer public canary.

Source checkouts on the `canary` channel still resolve the R2 channel record
(`hermes_cli/source_releases.py`). No job advances that record any more; it
moved with the Electron bundle publication.

## Explicit exclusions and policy

- Install/update E2E is **not** deferred. Only a claim without the
  `install-e2e` lane removes it, and the gate then requires it to be skipped.
- PR-only history, label and diff review checks do not apply to a stable tag.
  All applicable source CI jobs still run, regardless of changed paths.
- OSV vulnerability findings retain their existing advisory policy. Required
  scanner execution failures are failures, not advisory findings.
- Native Linux PM bundles, Docker, Nix and install/update checks remain required.
- Housekeeping, autofix, comment and skills-index/deploy workflows are not
  release acceptance suites.

## Implementation ownership

Actions owns job ordering, runner selection, permissions and environments.
Python owns shared release admission, the gates, the receipt and alias
promotion under `scripts/releases/`. Gate jobs use only Python's standard
library; they do not install the application or the JS workspace to report a
verdict.

Signing and publication credentials stay in their protected job environments.
The source CI call does not inherit deployment secrets. Configure the existing
release-signing and container-publish environments before running this pipeline.
