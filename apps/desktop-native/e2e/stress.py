#!/usr/bin/env python3
"""Click one button pair over and over, to measure how often a click misses its widget.

    python3 stress.py --clicks 100     # Pause / Resume on a scheduled job

Each click goes through ``App.click`` exactly as in a scenario and must show its effect in
the model, then in the gateway's own answer. A click that does not is a miss: its press
receipt, the rect it aimed at and a screenshot go to the artifacts directory. A model that
reports the change settled before the gateway has it is counted too. Either exits 1.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import clickthrough
import common
import harness
import pages
import x11
from driver import App, ScenarioFailed


def run(args) -> int:
    binary, _ = common.app_binary(build=not args.no_build, profile=args.profile)
    artifacts = common.artifacts_dir("stress")
    misses, ahead, retried, started = [], [], 0, time.monotonic()
    with x11.Xvfb.start(*common.SIZE) as server, harness.backend() as backend:
        app = App(binary, backend, server, artifacts, log_name="app-stress.log")
        try:
            app.start()
            clickthrough.boot(app, {})
            _profile, jobs_path, job_id = pages.cron_create(app, {})
            for index in range(args.clicks):
                action, enabled = ("pause", False) if index % 2 == 0 else ("resume", True)
                before = app.clicks_retried
                try:
                    app.click(f"cron.action.{action}")
                    app.wait(f"click {index}: the job {action}d", lambda dump, enabled=enabled: (
                        pages.cron_job(dump, job_id)["enabled"] is enabled and pages.cron_settled(dump, job_id)),
                        args.effect_timeout)
                except ScenarioFailed as error:
                    dump = app.dump()
                    misses.append({"click": index, "action": action, "error": str(error)[:300],
                                   "press": dump.get("press"), "frame": dump.get("frame"),
                                   "hit": {key: rect for key, rect in dump.get("hit", {}).items()
                                           if key.startswith("cron.action.")}})
                    app.shot(f"miss-{index}")
                    break
                # What the scenario asks next: the gateway agrees with the model.
                served = pages.rest_ok(app, jobs_path)[0]["enabled"]
                if served is not enabled:
                    ahead.append(index)
                    pages.rest_until(app, f"the gateway to {action} the job", jobs_path,
                                     lambda body, enabled=enabled: body[0]["enabled"] is enabled)
                retried += app.clicks_retried - before
        finally:
            app.stop()
    report = {"clicks": args.clicks, "misses": len(misses), "retried": retried,
              "model_ahead_of_gateway": ahead,
              "seconds": round(time.monotonic() - started, 1), "detail": misses, "artifacts": str(artifacts)}
    print(json.dumps(report, indent=1))
    return 1 if misses or ahead else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--clicks", type=int, default=100)
    parser.add_argument("--effect-timeout", type=float, default=30.0)
    parser.add_argument("--no-build", action="store_true", help="use the existing binary as is")
    parser.add_argument("--profile", default="debug", choices=("debug", "release"))
    try:
        return run(parser.parse_args(argv))
    except (common.E2EError, harness.HarnessError, x11.X11Error) as error:
        print(f"stress: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
