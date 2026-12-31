#!/usr/bin/env bash
# Install a bundle the way a customer does on a Mac without Xcode or the Command Line Tools, then
# start the login service, build and open Hermes Desktop, quit it and open it again. Fails if
# Apple's "install developer tools" dialog appears at any step (#367).
#   bash clean_mac_smoke.sh hermes-slim-....tar.zst
# DESTRUCTIVE: for a disposable CI Mac. Hides the installed developer tools until it exits.
set -euo pipefail
archive="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
[ "${CI:-}" = true ] || { echo "refusing to run outside CI: it moves Xcode aside" >&2; exit 2; }
dialog="Install Command Line Developer Tools"
desktop_log="$HOME/.hermes/logs/desktop.log"
ready="Hermes gateway is ready"

step() { echo; echo "=== $*"; }
fail() { echo "::error::$*"; exit 1; }
prompted() { pgrep -fl "$dialog" >/dev/null; }
no_prompt() { if prompted; then fail "developer tools dialog opened during: $1"; fi; echo "no developer tools prompt: $1"; }
# wait_for SECONDS COMMAND...
wait_for() {
  local deadline=$((SECONDS + $1)); shift
  until "$@"; do [ "$SECONDS" -lt "$deadline" ] || return 1; sleep 2; done
}

hidden=()
restore() {
  local path
  for path in ${hidden[@]+"${hidden[@]}"}; do sudo mv "$path.hidden" "$path"; done
  sudo xcode-select --reset || true
}
trap restore EXIT

step "hide the developer tools"
sw_vers; uname -m
for path in /Library/Developer/CommandLineTools /Applications/Xcode*.app; do
  [ -e "$path" ] || [ -L "$path" ] || continue
  sudo mv "$path" "$path.hidden"
  hidden+=("$path")
done
sudo xcode-select --reset || true
unset DEVELOPER_DIR SDKROOT
export PATH="$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
if xcode-select -p; then fail "developer tools are still installed"; fi
prompted && fail "the dialog was already open"

step "install, set up and start the login service"
placeholder_key="sk-or-v1-$(printf '%064d' 0)"  # right shape, no account behind it
sh "$repo/slim/install.sh" --archive "$archive" -- --non-interactive --first-name Ada --last-name Lovelace \
  --openrouter-key "$placeholder_key" --skip-online-checks
sleep 45  # the gateway probes the local toolchain in the background after /health answers
hermes gateway status
no_prompt "install and gateway start"

step "build Hermes Desktop"
hermes desktop --build-only
no_prompt "desktop build"
for helper in command-screenshot-monitor hud-modifier-monitor; do
  find "$HOME/.hermes-slim/current/app/apps/desktop/release" -path "*.app/*" -name "$helper" -perm -u+x | grep -q . ||
    fail "the packaged app lacks $helper"
done

open_desktop() {
  local before; before="$(grep -c "$ready" "$desktop_log" 2>/dev/null || true)"
  hermes desktop >"$RUNNER_TEMP/desktop.out" 2>&1 &
  connected() { [ "$(grep -c "$ready" "$desktop_log" 2>/dev/null || true)" -gt "${before:-0}" ]; }
  wait_for 240 connected || { tail -50 "$RUNNER_TEMP/desktop.out" "$desktop_log"; fail "$1: Desktop never reached the gateway"; }
  sleep 10
  pgrep -f "Helper \\(Renderer\\)" >/dev/null || { tail -50 "$desktop_log"; fail "$1: no renderer process"; }
  no_prompt "$1"
}
quit_desktop() {
  pkill -f "Contents/MacOS/Hermes" || true
  gone() { ! pgrep -f "Helper \\(Renderer\\)" >/dev/null; }
  wait_for 60 gone || fail "Desktop did not quit"
}

step "open Desktop, quit, reopen"
open_desktop "first Desktop launch"
quit_desktop
open_desktop "second Desktop launch"
quit_desktop
hermes gateway status

step "control: Apple's python3 stub does open the dialog here"
/usr/bin/python3 --version || true
wait_for 30 prompted || fail "the stub opened no dialog, so the checks above prove nothing"
echo; echo "CLEAN MAC SMOKE PASSED"
