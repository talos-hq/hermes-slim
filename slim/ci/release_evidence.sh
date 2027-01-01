#!/usr/bin/env bash
# A release tag publishes only when the nightly-only macOS/Windows workflows
# have passed for this exact commit. Fails closed.
#
#   GH_TOKEN=.. GH_REPO=owner/repo SHA=<40 hex> release_evidence.sh
#
# A run counts only if it was scheduled or dispatched and every expected job
# concluded success with no failed step: job-level continue-on-error lets a run
# report success while a platform never ran.
set -euo pipefail

: "${GH_REPO:?}" "${SHA:?}"
missing=()

require() { # workflow-file, then one job-name prefix per argument
  local workflow=$1 run jobs prefix ok
  shift
  for run in $(gh api "repos/$GH_REPO/actions/workflows/$workflow/runs?head_sha=$SHA&status=completed&per_page=100" \
      --jq '.workflow_runs[] | select(.event == "schedule" or .event == "workflow_dispatch") | .id'); do
    jobs=$(gh api "repos/$GH_REPO/actions/runs/$run/jobs?filter=latest&per_page=100")
    ok=true
    for prefix in "$@"; do
      jq -e --arg p "$prefix" '[.jobs[] | select(.name | startswith($p))]
        | length > 0 and all(.conclusion == "success"
            and ([.steps[]? | select(.conclusion == "failure" or .conclusion == "timed_out")] | length == 0))' \
        <<<"$jobs" >/dev/null || ok=false
    done
    if [ "$ok" = true ]; then
      echo "$workflow: run $run passed for $SHA"
      return 0
    fi
  done
  missing+=("$workflow")
}

require slim-macos-installer.yml "bundle (darwin-arm64" "bundle (darwin-x64" "pkg" "notarize" \
  "verify (macos-15-intel" "verify (macos-26"
require slim-install-audit.yml "audit (windows-x64)" "audit (windows-arm64)" "audit (macos-x64)" "audit (macos-arm64)"

if [ ${#missing[@]} -gt 0 ]; then
  for workflow in "${missing[@]}"; do
    echo "::error::$workflow has no fully passing run for $SHA. Run: gh workflow run $workflow -R $GH_REPO --ref <release tag>, wait for it, then re-run this release."
  done
  exit 1
fi
