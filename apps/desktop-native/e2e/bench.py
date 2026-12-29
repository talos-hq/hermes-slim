"""Build both profiles with --features frame-bench, then run from desktop-native."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def fixture(case):
    name = "landing" if case == "idle_landing" else "conversation"
    state = json.loads(Path(f"fixtures/{name}.json").read_text(encoding="utf-8"))
    if case == "dense_sidebar_scroll":
        state["sessions"] = [
            dict(state["sessions"][0], session_id=f"chat-{i}", title=f"Deployment {i} · review the onboarding funnel")
            for i in range(201)
        ]
    if case == "long_transcript_scroll":
        items = state["active"]["items"]
        cron = dict(items[0], text="Cronjob Response (job_id: 6f3b2d2a)\n------------\nArchive failed outside workspace. Check the output log and retry.")
        state["active"]["items"] = [
            entry for i in range(50)
            for entry in (cron, dict(items[2], tool_id=f"call-{i}"), items[4])
        ]
    return state


def main():
    print("profile case hidpi p50 p95 p99 fps cpu% layout paint present", flush=True)
    with tempfile.TemporaryDirectory(dir="target") as tmp:
        path = Path(tmp) / "fixture.json"
        for profile in sys.argv[1:] or ["release", "debug"]:
            for hd in (False, True):
                for case in ("idle_landing", "dense_sidebar_scroll", "long_transcript_scroll",
                             "streaming_markdown", "resize_burst"):
                    env = dict(os.environ, KERNAL_FRAME_BENCH=case, HERMES_HOME=tmp)
                    env.pop("WAYLAND_DISPLAY", None)
                    env.pop("BENCH_HIDPI", None)
                    if hd:
                        env["BENCH_HIDPI"] = "1"
                    path.write_text(json.dumps(fixture(case)), encoding="utf-8")
                    result = subprocess.check_output(
                        ["timeout", "--kill-after=5", "60", f"target/{profile}/hermes-desktop",
                         "--fixture", path, "--size", "1920x1200" if hd else "1280x800"],
                        env=env, text=True, timeout=70)
                    print(profile, result.strip(), flush=True)


if __name__ == "__main__":
    main()
