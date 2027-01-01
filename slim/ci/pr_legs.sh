#!/usr/bin/env bash
# macOS and Windows build only nightly and for release (owner decision). Narrow
# the slim/ci_legs.py plan for pull requests and ordinary pushes to Linux x64.
#
#   EVENT=<event> GITHUB_REF=<ref> INCLUDE=<matrix json> PLAN=<plan json> pr_legs.sh
#
# Prints `include=` and `plan=` lines for $GITHUB_OUTPUT.
set -euo pipefail

narrow=false
case "$EVENT" in
  pull_request) narrow=true ;;
  push) [[ "$GITHUB_REF" == refs/tags/v* ]] || narrow=true ;;
esac

if [ "$narrow" = true ]; then
  INCLUDE=$(jq -c '[.[] | select(.target == "linux-x64")]' <<<"$INCLUDE")
  PLAN=$(jq -c '.run_parity_gate = false | .run_sign_windows_linux = false' <<<"$PLAN")
fi
jq -e 'length > 0' <<<"$INCLUDE" >/dev/null || { echo "::error::no bundle legs left" >&2; exit 1; }
printf 'include=%s\nplan=%s\n' "$(jq -c . <<<"$INCLUDE")" "$(jq -c . <<<"$PLAN")"
