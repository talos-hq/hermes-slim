#!/usr/bin/env python3
"""One entry point for the native desktop E2E layers, with a timing table.

    python3 run.py --fast    # fixture snapshots + backend probe (default)
    python3 run.py --all     # + Xvfb click-through

The app is built once (``soldr cargo build``), then the layers run concurrently: each
owns its temp home, ports and X display, so wall time is the slowest layer, not the sum.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import clickthrough
import common
import harness
import snapshots
import x11


def layer_snapshots(options) -> dict:
    args = SimpleNamespace(only=[], update=options.update, no_build=True, profile=options.profile, jobs=16,
                           fuzz=snapshots.DEFAULT_FUZZ_PERCENT, max_diff=snapshots.DEFAULT_MAX_DIFF)
    passed, results, timings = snapshots.run(args)
    rows = [(f"snapshot:{r.name}", r.status, r.seconds, r.detail) for r in results]
    return {"ok": passed, "rows": rows, "note": timings["index"]}


def layer_probe(_options) -> dict:
    timings, _receipts = harness.run_probe()
    rows = [(f"probe:{name}", "ok", seconds, "") for name, seconds in timings.items() if name != "total"]
    return {"ok": True, "rows": rows, "note": ""}


def layer_clickthrough(options) -> dict:
    args = SimpleNamespace(only=[], no_build=True, profile=options.profile, slow_interval=0.25,
                           serial=options.serial)
    passed, outcomes, timings = clickthrough.run(args)
    rows = [(f"click:setup[{group}]", "ok", timing["setup"], f"Xvfb + backend + app window; group total {timing['total']}s")
            for group, timing in timings["groups"].items()]
    rows += [(f"click:{o.name}", o.status, o.seconds, o.detail) for o in outcomes]
    return {"ok": passed, "rows": rows, "note": timings["artifacts"]}


LAYER_ERRORS = (common.E2EError, harness.HarnessError, x11.X11Error, AssertionError, OSError,
                subprocess.TimeoutExpired)
LAYERS = {"snapshots": layer_snapshots, "probe": layer_probe, "clickthrough": layer_clickthrough}


def timed(name: str, options) -> dict:
    started = time.monotonic()
    try:
        result = LAYERS[name](options)
    except LAYER_ERRORS as error:  # a layer that cannot start or assert fails; the others still report
        result = {"ok": False, "rows": [(name, "error", 0.0, f"{type(error).__name__}: {error}"[:400])], "note": ""}
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fast", action="store_true", help="snapshots + backend probe (default)")
    mode.add_argument("--all", action="store_true", help="fast + Xvfb click-through")
    parser.add_argument("--update", action="store_true", help="rebless the snapshot goldens")
    parser.add_argument("--no-build", action="store_true", help="use the existing binary as is")
    parser.add_argument("--profile", default="debug", choices=("debug", "release"))
    parser.add_argument("--serial", action="store_true", help="run the layers one after another")
    options = parser.parse_args(argv)
    names = ["snapshots", "probe"] + (["clickthrough"] if options.all else [])

    started = time.monotonic()
    try:
        _binary, build_seconds = common.app_binary(build=not options.no_build, profile=options.profile)
    except common.E2EError as error:
        print(f"run: {error}", file=sys.stderr)
        return 2
    with ThreadPoolExecutor(max_workers=1 if options.serial else len(names)) as pool:
        results = dict(zip(names, pool.map(lambda name: timed(name, options), names)))
    total = round(time.monotonic() - started, 2)

    print(f"{'step':34} {'status':7} {'seconds':>8}  detail")
    print(f"{'build (soldr cargo build)':34} {'ok':7} {build_seconds:8.2f}")
    for name in names:
        for step, status, seconds, detail in results[name]["rows"]:
            print(f"{step:34} {status:7} {seconds:8.2f}  {detail[:110]}")
    print("-" * 60)
    for name in names:
        result = results[name]
        print(f"{name:34} {'PASS' if result['ok'] else 'FAIL':7} {result['seconds']:8.2f}  {result['note']}")
    print(f"{'wall time':34} {'':7} {total:8.2f}")
    return 0 if all(result["ok"] for result in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
