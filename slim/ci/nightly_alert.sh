#!/usr/bin/env bash
# Tell someone about a nightly that failed, or never got a runner, through one
# tracking issue (the mechanism slim-upstream-sync.yml already uses).
#
#   nightly_alert.sh run <workflow-name>    jobs of the current run (RUN_ID)
#   nightly_alert.sh stale <workflow-file>...  workflows with no run in MAX_AGE_HOURS
#
# Needs GH_TOKEN (issues: write, actions: read), GH_REPO, RUN_URL.
set -euo pipefail

: "${GH_REPO:?}" "${RUN_URL:?}"
mode=$1
shift
title="Slim nightly failures"
problems=""

case "$mode" in
  run)
    : "${RUN_ID:?}"
    # Still-running jobs (this one) have a null conclusion.
    problems=$(gh api "repos/$GH_REPO/actions/runs/$RUN_ID/jobs?filter=latest&per_page=100" | jq -r '.jobs[]
      | ([.steps[]? | select(.conclusion == "failure" or .conclusion == "timed_out")] | length > 0) as $step
      | select(.conclusion != null and (.conclusion == "failure" or .conclusion == "timed_out"
          or .conclusion == "cancelled" or $step))
      | "- \(.name): \(if (.runner_name // "") == "" then "never got a runner" else .conclusion end)"')
    subject="$1"
    ;;
  stale)
    since=$(date -u -d "-${MAX_AGE_HOURS:-36} hours" +%Y-%m-%dT%H:%M:%SZ)
    for workflow in "$@"; do
      count=$(gh api "repos/$GH_REPO/actions/workflows/$workflow/runs?created=%3E%3D$since&per_page=100" \
        --jq '[.workflow_runs[] | select(.event == "schedule" or .event == "workflow_dispatch")] | length')
      [ "$count" -gt 0 ] || problems+="- $workflow: no nightly run since $since"$'\n'
    done
    subject="missing nightly"
    ;;
  *) echo "usage: nightly_alert.sh run|stale ..." >&2; exit 2 ;;
esac

if [ -z "$problems" ]; then
  echo "nothing to report"
  exit 0
fi

body=$(printf '**%s** %s\n\n%s\n' "$subject" "$RUN_URL" "$problems")
issue=$(gh issue list -R "$GH_REPO" --state open --search "\"$title\" in:title" \
  --json number,title --jq "[.[] | select(.title == \"$title\")][0].number // empty")
if [ -z "$issue" ]; then
  gh issue create -R "$GH_REPO" --title "$title" --body "$body"
else
  gh issue comment "$issue" -R "$GH_REPO" --body "$body"
fi
