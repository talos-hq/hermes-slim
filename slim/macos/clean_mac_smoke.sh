#!/usr/bin/env bash
# Install a bundle the way a customer does on a Mac without Xcode or the Command Line Tools, then
# start the login service, build and open Hermes Desktop, quit it and open it again. Fails if any
# step launches one of Apple's developer tool stubs (/usr/bin/python3, git, xcrun, ...), which on
# such a Mac opens the "install developer tools" dialog (#367). The trace is of every exec on the
# machine, because a hosted runner may resolve a stub that would open the dialog elsewhere.
#   bash clean_mac_smoke.sh hermes-slim-....tar.zst
# DESTRUCTIVE: for a disposable CI Mac. Hides the installed developer tools until it exits.
set -euo pipefail
archive="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
[ "${CI:-}" = true ] || { echo "refusing to run outside CI: it moves Xcode aside" >&2; exit 2; }
trace="$RUNNER_TEMP/exec.jsonl"
stubs="$RUNNER_TEMP/stubs.txt"
desktop_log="$HOME/.hermes/logs/desktop.log"
ready="Hermes gateway is ready"

step() { echo; echo "=== $*"; }
fail() { echo "::error::$*"; exit 1; }
# wait_for SECONDS COMMAND...
wait_for() {
  local deadline=$((SECONDS + $1)); shift
  until "$@"; do [ "$SECONDS" -lt "$deadline" ] || return 1; sleep 2; done
}

# eslogger buffers its output: push execs through it until this call's own marker comes out.
sync_trace() {
  local mark; mark="clean-mac-mark-$(uuidgen)"
  /bin/echo "$mark" >/dev/null
  flushed() { for _ in $(seq 50); do /usr/bin/true; done; grep -q "$mark" "$trace"; }
  wait_for 120 flushed || fail "the exec trace stopped"
  upto="$(wc -l <"$trace" | tr -d ' ')"
}
# Stub launches between two trace lines, as "caller -> stub args".
stub_launches() {
  /usr/bin/perl -MJSON::PP -e '
    my ($trace, $stubs, $from, $upto) = @ARGV;
    open my $s, "<", $stubs or die; my %stub = map { chomp; $_ => 1 } <$s>;
    open my $t, "<", $trace or die;
    while (my $line = <$t>) {
      next if $. <= $from;
      last if $. > $upto;
      my $e = decode_json($line);
      my $exec = $e->{event}{exec};
      my $path = $exec->{target}{executable}{path};
      print "$e->{process}{executable}{path} -> $path @{$exec->{args} || []}\n" if $stub{$path};
    }' "$trace" "$stubs" "$1" "$2"
}
seen=0
no_stub() {
  local launches
  sync_trace
  launches="$(stub_launches "$seen" "$upto")"
  seen="$upto"
  [ -z "$launches" ] || { echo "$launches"; fail "$1 launched a developer tool stub"; }
  echo "no developer tool stub launched: $1"
}

hidden=()
restore() {
  local path
  sudo pkill eslogger || true
  for path in ${hidden[@]+"${hidden[@]}"}; do sudo mv "$path.hidden" "$path"; done
  sudo xcode-select --reset || true
}
trap restore EXIT

step "find the stubs, then hide the developer tools"
for tool in /usr/bin/*; do
  case "$tool" in */xcode-select) continue ;; esac  # a real binary, and the safe way to ask
  if otool -L "$tool" 2>/dev/null | grep -q libxcselect; then echo "$tool"; fi
done >"$stubs"
echo "$(wc -l <"$stubs") stubs"
for tool in python3 git xcrun; do grep -qx "/usr/bin/$tool" "$stubs" || fail "/usr/bin/$tool not recognised as a stub"; done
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
# eslogger drops events from its own process group, which would hide everything this script runs.
sudo /usr/bin/perl -e 'setpgrp; exec @ARGV' eslogger exec >"$trace" 2>"$RUNNER_TEMP/eslogger.err" &
wait_for 30 test -s "$trace" || { cat "$RUNNER_TEMP/eslogger.err"; fail "no exec trace"; }

step "install, set up and start the login service"
placeholder_key="sk-or-v1-$(printf '%064d' 0)"  # right shape, no account behind it
sh "$repo/slim/install.sh" --archive "$archive" -- --non-interactive --first-name Ada --last-name Lovelace \
  --openrouter-key "$placeholder_key" --skip-online-checks
sleep 45  # the gateway probes the local toolchain in the background after /health answers
hermes gateway status
no_stub "install and gateway start"

step "build Hermes Desktop"
hermes desktop --build-only
no_stub "desktop build"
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
  no_stub "$1"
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

step "control: the trace does catch a stub"
/usr/bin/python3 --version || true
sync_trace
control="$(stub_launches "$seen" "$upto")"
echo "$control"
case "$control" in *"-> /usr/bin/python3 "*) ;; *) fail "the trace missed a stub, so the checks above prove nothing" ;; esac
echo; echo "CLEAN MAC SMOKE PASSED"
