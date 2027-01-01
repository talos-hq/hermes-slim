#!/usr/bin/env bash
# Tests for slim/ci/*.sh and for the "macOS/Windows only nightly and release"
# rule, against a fake `gh` that serves fixtures. Needs bash and jq.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
tmp=$(mktemp -d)
trap 'find "$tmp" -type f -delete; find "$tmp" -depth -type d -empty -delete' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

include='[{"target":"win32-x64"},{"target":"darwin-x64"},{"target":"linux-x64"},{"target":"linux-arm64"}]'
plan='{"run_parity_gate":true,"run_sign_windows_linux":true,"run_release":false}'
legs() {
  EVENT=$1 GITHUB_REF=$2 INCLUDE=$include PLAN=$plan bash "$root/slim/ci/pr_legs.sh"
}
targets() { sed -n 's/^include=//p' | jq -r '[.[].target] | join(",")'; }
all=win32-x64,darwin-x64,linux-x64,linux-arm64
for case in "pull_request refs/pull/1/merge linux-x64" "push refs/heads/main linux-x64" \
    "push refs/tags/v1.0.0 $all" "workflow_dispatch refs/heads/main $all"; do
  read -r event ref want <<<"$case"
  got=$(legs "$event" "$ref" | targets)
  [ "$got" = "$want" ] || fail "$event $ref: legs $got, want $want"
done
legs push refs/heads/main | grep -q '"run_parity_gate":false,"run_sign_windows_linux":false' \
  || fail "push keeps a cross-platform job"

for workflow in slim-macos-installer slim-install-audit; do
  if sed -n '/^on:/,/^permissions:/p' "$root/.github/workflows/$workflow.yml" | grep -Eq '^  (pull_request|push|merge_group)'; then
    fail "$workflow runs on a PR, queue or push"
  fi
done

# No push of these starts a Windows or macOS job, and only pm-bundle (Linux legs)
# may run on a pull request.
on_block() { sed -n '/^on:/,/^permissions:/p' "$root/.github/workflows/$1.yml"; }
for workflow in windows-desktop-attach-e2e windows-install-update-e2e windows-bundle-sdk pm-bundle; do
  ! on_block "$workflow" | grep -q '^  push' || fail "$workflow runs on push"
  [ "$workflow" = pm-bundle ] || ! on_block "$workflow" | grep -q '^  pull_request' || fail "$workflow runs on PRs"
done
pr_matrix=$(grep -A1 "fromJSON(github.event_name == 'pull_request'" "$root/.github/workflows/pm-bundle.yml" | sed -n "2s/.*&& '\(.*\)'.*/\1/p")
[ "$(jq -r '[.[].label] | join(",")' <<<"$pr_matrix")" = linux-x64,linux-arm64 ] \
  || fail "pm-bundle stages macOS or Windows on PRs"

! sed -n '/^on:/,/^permissions:/p' "$root/.github/workflows/slim-bundle.yml" | grep -A1 '^  push:' \
  | grep -q 'branches' || fail "slim-bundle runs on a branch push"

# bundle runs beside unit on a PR, so release itself must wait for unit.
job_needs() { sed -n "/^  $1:\$/,/^    needs:/p" "$root/.github/workflows/slim-bundle.yml" | tail -n 1; }
[[ "$(job_needs release)" == *unit* ]] || fail "release does not need unit"
[[ "$(job_needs bundle)" != *unit* ]] || fail "bundle waits for unit"

# Fake gh: `gh api <path> [--jq F]` serves $FIXTURES/<key>.json; issue writes are logged.
cat > "$tmp/gh" <<'GH'
#!/usr/bin/env bash
if [ "$1" = issue ]; then
  [ "$2" = list ] && exit 0
  printf '%s\n' "$*" >> "$FIXTURES/issues.log"
  exit 0
fi
path=$2
case "$path" in
  */workflows/slim-macos-installer.yml/runs*) key=installer ;;
  */workflows/slim-install-audit.yml/runs*) key=audit ;;
  */runs/1/jobs*) key=jobs1 ;;
  */runs/2/jobs*) key=jobs2 ;;
  *) key=none ;;
esac
file=$FIXTURES/$key.json
[ -f "$file" ] || file=$FIXTURES/none.json
if [ "${3:-}" = --jq ]; then jq -r "$4" "$file"; else cat "$file"; fi
GH
chmod +x "$tmp/gh"
unset BASH_ENV # a shell startup file must not put a real gh back in front
export PATH="$tmp:$PATH" FIXTURES="$tmp" GH_REPO=o/r RUN_URL=https://example.invalid/run
echo '{"workflow_runs":[],"jobs":[]}' > "$tmp/none.json"
echo '{"workflow_runs":[{"id":1,"event":"schedule"}]}' > "$tmp/installer.json"
echo '{"workflow_runs":[{"id":2,"event":"workflow_dispatch"}]}' > "$tmp/audit.json"
jobs() {
  jq -n --args '{jobs: [$ARGS.positional[] | {name: ., conclusion: "success", runner_name: "r", steps: []}]}' "$@"
}
jobs "bundle (darwin-arm64, x)" "bundle (darwin-x64, x)" pkg notarize "verify (macos-15-intel, x)" "verify (macos-26, x)" > "$tmp/jobs1.json"
jobs "audit (windows-x64)" "audit (windows-arm64)" "audit (macos-x64)" "audit (macos-arm64)" > "$tmp/good.json"
cp "$tmp/good.json" "$tmp/jobs2.json"
evidence() { SHA=abc bash "$root/slim/ci/release_evidence.sh" >/dev/null 2>&1; }
evidence || fail "a fully passing pair of runs was refused"
jq '.jobs[3] |= (.conclusion = "cancelled" | .runner_name = "")' "$tmp/good.json" > "$tmp/jobs2.json"
evidence && fail "a never-started macOS audit was accepted"
RUN_ID=2 bash "$root/slim/ci/nightly_alert.sh" run slim-install-audit >/dev/null
grep -q "never got a runner" "$tmp/issues.log" || fail "no alert for a never-started job"
jq '.jobs[3].steps = [{conclusion: "failure"}]' "$tmp/good.json" > "$tmp/jobs2.json"
evidence && fail "a failed step hidden by continue-on-error was accepted"
jq 'del(.jobs[3])' "$tmp/good.json" > "$tmp/jobs2.json"
evidence && fail "a missing platform was accepted"
cp "$tmp/none.json" "$tmp/audit.json"
evidence && fail "a commit without a run was accepted"
: > "$tmp/issues.log"
RUN_ID=1 bash "$root/slim/ci/nightly_alert.sh" run slim-macos-installer >/dev/null
[ ! -s "$tmp/issues.log" ] || fail "alert on a green run"
bash "$root/slim/ci/nightly_alert.sh" stale slim-install-audit.yml >/dev/null
grep -q "no nightly run" "$tmp/issues.log" || fail "no alert for a nightly that never ran"
echo "slim/ci script tests passed"
