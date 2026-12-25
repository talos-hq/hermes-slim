#!/usr/bin/env python3
"""Xvfb click-through: the real app, a real window, real synthetic input, a real gateway.

One private ``Xvfb`` and one isolated backend (``harness.backend``: mock model + real
Hermes gateway) are shared by every scenario. The app runs with ``DISPLAY`` pointing at
the private server and ``HERMES_DESKTOP_HERMES`` at the isolated ``hermes`` wrapper.
Input is injected through XTEST (``x11.Display``); assertions read the app's own
``--dump-state`` file (the model as JSON plus the on-screen rectangle of every
clickable widget), so a scenario survives layout changes and fails on behaviour.

    python3 clickthrough.py                 # all scenarios
    python3 clickthrough.py hello approval  # a subset (boot always runs first)
    python3 clickthrough.py --list

Every scenario saves ``<name>.png`` (and ``<name>.FAIL.png`` + ``<name>.state.json`` on
failure) to the artifacts directory.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import common
import harness
import mock_llm
import x11

NAV_PAGES = ("settings", "models", "capabilities", "cron", "profiles", "messaging", "memory", "logs")
STEP_TIMEOUT = 30
CLICK_SETTLE = 0.12
SECOND_MODEL = "mock-model-2"
KEY_SECRET = "sk-e2e-0123456789abcdefSECRETvalue"


class ScenarioFailed(AssertionError):
    pass


@dataclass
class Outcome:
    name: str
    title: str
    status: str = "pass"     # pass | fail | skip
    detail: str = ""
    seconds: float = 0.0
    screenshots: list = field(default_factory=list)


class App:
    """The app under test: its process, its window, its state dump and the input driver."""

    def __init__(self, binary: Path, backend: harness.Backend, server: x11.Xvfb, artifacts: Path):
        self.binary, self.backend, self.server, self.artifacts = binary, backend, server, artifacts
        self.dump_path = backend.root / "desktop-state.json"
        self.log_path = artifacts / "app.log"
        self.display = x11.Display(server.display)
        self.process: subprocess.Popen | None = None
        self.window = x11.Window(0, 0, 0, *common.SIZE)  # replaced by the real one in start()
        self._last_dump: dict = {}

    def start(self) -> None:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "HOME": str(self.backend.user),
            "DISPLAY": self.server.display, "HERMES_DESKTOP_HERMES": str(self.backend.wrapper),
            "HERMES_DESKTOP_CWD": str(self.backend.user), "RUST_BACKTRACE": "1",
        }
        size = f"{common.SIZE[0]}x{common.SIZE[1]}"
        log = self.log_path.open("ab")
        self.process = subprocess.Popen([str(self.binary), "--size", size, "--dump-state", str(self.dump_path)],
                                        env=env, cwd=self.backend.user, stdin=subprocess.DEVNULL, stdout=log,
                                        stderr=subprocess.STDOUT, start_new_session=True)
        log.close()
        try:
            self.window = self.display.find_window(timeout=20)
        except x11.X11Error as error:
            raise ScenarioFailed(f"{error}; app log tail: {self.log_tail()}") from None
        self.display.focus(self.window.id)

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.display.close()

    def log_tail(self, lines: int = 12) -> str:
        with contextlib.suppress(OSError):
            return " | ".join(self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
        return ""

    # ---- state --------------------------------------------------------------------------

    def dump(self) -> dict:
        """The latest complete state dump (the app renames it into place, so reads never tear)."""
        with contextlib.suppress(OSError, ValueError):
            self._last_dump = json.loads(self.dump_path.read_text(encoding="utf-8"))
        return self._last_dump

    def state(self) -> dict:
        return self.dump().get("state") or {}

    def wait(self, what: str, predicate, timeout: float = STEP_TIMEOUT):
        """Poll the dump until ``predicate(dump)`` is truthy; fail with the model's view of the world."""
        deadline = time.monotonic() + timeout
        while True:
            dump = self.dump()
            with contextlib.suppress(KeyError, TypeError, IndexError, AttributeError):
                value = predicate(dump)
                if value:
                    return value
            if self.process and self.process.poll() is not None:
                raise ScenarioFailed(f"app exited {self.process.returncode} while waiting for {what}: "
                                     f"{self.log_tail()}")
            if time.monotonic() >= deadline:
                raise ScenarioFailed(f"timed out after {timeout}s waiting for {what}; {summarize(dump)}")
            time.sleep(0.02)

    # ---- input --------------------------------------------------------------------------

    def rect(self, widget: str, timeout: float = STEP_TIMEOUT) -> list:
        return self.wait(f"widget {widget!r} on screen", lambda dump: dump["hit"].get(widget), timeout)

    def click(self, widget: str, timeout: float = STEP_TIMEOUT) -> None:
        """Click the middle of a widget, then give the app frames to act on it.

        egui hit-tests once per frame at the latest pointer position, so a click and the next
        pointer move landing in one frame are attributed to the wrong widget. No person is that
        fast; scenarios also confirm each click's effect in the model before the next input.
        """
        x, y, width, height = self.rect(widget, timeout)
        self.display.click(self.window.x + round(x + width / 2), self.window.y + round(y + height / 2), hold=0.05)
        time.sleep(CLICK_SETTLE)

    def new_session(self) -> None:
        self.click("sidebar.new_session")
        self.wait("the empty new-session screen after clicking New session",
                  lambda dump: dump["state"]["page"] == "chat" and dump["state"]["active"] is None, 10)

    def submit(self, text: str) -> None:
        """Focus the composer by clicking it, type ``text`` key by key, press Enter."""
        self.click("composer.input")
        self.display.type_text(text)
        self.wait(f"composer to hold {text!r}", lambda dump: dump["state"]["composer"] == text, 10)
        self.display.key("Return")

    def shot(self, name: str) -> Path:
        self.display.sync()
        time.sleep(0.15)  # two frames: the dump is written before the paint it describes reaches the server
        return self.display.screenshot(self.window).save_png(self.artifacts / f"{name}.png")


def items(dump: dict) -> list:
    return ((dump.get("state") or {}).get("active") or {}).get("items") or []


def assistant_text(dump: dict) -> str:
    return "\n".join(item.get("text", "") for item in items(dump) if item.get("kind") == "assistant")


def idle(dump: dict) -> bool:
    active = dump["state"]["active"]
    return not active["running"] and not any(item.get("streaming") for item in active["items"])


def summarize(dump: dict) -> str:
    state = dump.get("state") or {}
    active = state.get("active") or {}
    return json.dumps({
        "seq": dump.get("seq"), "connection": state.get("connection"), "page": state.get("page"),
        "sessions": len(state.get("sessions") or []), "active": active.get("session_id"),
        "running": active.get("running"), "composer": state.get("composer"), "notice": state.get("notice"),
        "items": [f"{item.get('kind')}:{str(item.get('text') or item.get('name'))[:40]}"
                  for item in (active.get("items") or [])[-6:]],
        "approval": bool(active.get("approval")), "hit": sorted(dump.get("hit") or {})[:40],
    })


# --------------------------------------------------------------------------- scenarios

def boot(app: App, ctx: dict) -> None:
    """(a) the app boots, attaches to the isolated gateway and reports connected"""
    app.wait("connection ready", lambda dump: dump["state"]["connection"]["state"] == "ready", 60)
    profile = app.state()["backend"]["profile_id"]
    if not Path(profile).resolve().is_relative_to(app.backend.root.resolve()):
        raise ScenarioFailed(f"the app attached to a foreign gateway: {profile}")
    app.rect("sidebar.new_session")
    app.rect("composer.input")


def hello(app: App, ctx: dict) -> None:
    """(b) New session -> type "hello" -> Enter -> the mock reply appears"""
    app.new_session()
    app.submit("hello")
    app.wait("the mock reply in the transcript",
             lambda dump: mock_llm.DEFAULT_REPLY in assistant_text(dump) and idle(dump))
    ctx["first_session"] = app.state()["active"]["session_id"]
    if not any(row["prompt"] == "hello" for row in app.backend.mock.requests):
        raise ScenarioFailed("the typed prompt never reached the model")


def approval(app: App, ctx: dict) -> None:
    """(c) approval trigger -> approval card -> click Approve once -> the turn completes"""
    app.submit(mock_llm.APPROVAL_COMMAND_TRIGGER)
    card = app.wait("the approval card", lambda dump: dump["state"]["active"]["approval"])
    if mock_llm.APPROVAL_COMMAND not in card["command"]:
        raise ScenarioFailed(f"approval card shows the wrong command: {card['command']!r}")
    app.rect("approval.once")
    app.shot("approval-card")
    ctx["extra_shots"] = ["approval-card"]
    app.click("approval.once")
    app.wait("the approved turn to complete",
             lambda dump: mock_llm.APPROVAL_DONE_REPLY in assistant_text(dump) and idle(dump)
             and not dump["state"]["active"]["approval"])
    if not any(row["tool_results"] for row in app.backend.mock.requests):
        raise ScenarioFailed("the approved command's result never reached the model")


def stop(app: App, ctx: dict) -> None:
    """(d) slow stream -> click Stop -> the turn ends interrupted"""
    app.submit(mock_llm.SLOW_STREAM_TRIGGER)
    app.wait("three streamed words", lambda dump: "slow-03" in assistant_text(dump))
    app.shot("stop-streaming")
    ctx["extra_shots"] = ["stop-streaming"]
    app.click("composer.stop")
    app.wait("the turn to end", idle)
    text = assistant_text(app.dump())
    if f"slow-{mock_llm.SLOW_WORDS:02d}" in text:
        raise ScenarioFailed("the slow stream ran to completion: Stop did nothing")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not any(row.get("aborted") for row in app.backend.mock.requests):
        time.sleep(0.05)
    if not any(row.get("aborted") for row in app.backend.mock.requests):
        raise ScenarioFailed("the gateway never hung up on the model stream")
    if "composer.stop" in app.dump()["hit"]:
        raise ScenarioFailed("Stop is still on screen after the turn ended")


def switch(app: App, ctx: dict) -> None:
    """(e) the session is in the sidebar; a second session; click the first -> transcript switches"""
    first = ctx.get("first_session") or app.state()["active"]["session_id"]
    app.wait("the first session in the sidebar",
             lambda dump: any(row["session_id"] == first for row in dump["state"]["sessions"]))
    app.new_session()
    app.submit("second session says hello")
    second = app.wait("a second session with its reply", lambda dump: (
        dump["state"]["active"]["session_id"] != first and mock_llm.DEFAULT_REPLY in assistant_text(dump)
        and idle(dump) and dump["state"]["active"]["session_id"]))
    app.wait("both sessions in the sidebar",
             lambda dump: {first, second} <= {row["session_id"] for row in dump["state"]["sessions"]})
    app.click(f"sidebar.session.{first}")
    app.wait("the first session's transcript", lambda dump: (
        dump["state"]["active"]["session_id"] == first and not dump["state"]["active"]["loading"]
        and any(item.get("kind") == "user" and item.get("text") == "hello" for item in items(dump))))


def clarify(app: App, ctx: dict) -> None:
    """(g) clarify trigger -> question card -> click the first choice -> the turn completes"""
    app.new_session()
    app.submit(mock_llm.BLOCKING_CLARIFY_TRIGGER)
    card = app.wait("the clarify card", lambda dump: dump["state"]["active"]["clarify"])
    if card["question"] != mock_llm.BLOCKING_CLARIFY_QUESTION:
        raise ScenarioFailed(f"clarify card shows the wrong question: {card['question']!r}")
    app.rect("clarify.choice.0")
    app.shot("clarify-card")
    ctx["extra_shots"] = ["clarify-card"]
    app.click("clarify.choice.0")
    app.wait("the answered turn to complete",
             lambda dump: mock_llm.CLARIFY_DONE_REPLY in assistant_text(dump) and idle(dump)
             and not dump["state"]["active"]["clarify"])
    answers = [result for row in app.backend.mock.requests for result in row["tool_results"] if "Yes" in result]
    if not answers:
        raise ScenarioFailed("the chosen answer never reached the model")


def markdown(app: App, ctx: dict) -> None:
    """(h) markdown-rich reply renders: heading, lists, fenced code arrive intact"""
    app.new_session()
    app.submit(mock_llm.MARKDOWN_TRIGGER)
    app.wait("the markdown reply", lambda dump: "A short block quote closes the reply." in assistant_text(dump)
             and idle(dump))
    text = assistant_text(app.dump())
    if text.strip() != mock_llm.MARKDOWN_REPLY.strip():
        raise ScenarioFailed(f"the reply text was altered in transit: {text!r}")


def hit_ending(app: App, prefix: str, suffix: str = "") -> str:
    """The id of the on-screen widget whose hit id starts and ends as given (its middle is data)."""
    return app.wait(f"a widget {prefix}*{suffix} on screen", lambda dump: next(
        (name for name in dump["hit"] if name.startswith(prefix) and name.endswith(suffix)), None))


def open_picker(app: App) -> dict:
    """Open the picker from the footer's model button; before the first session the footer
    names no model (the app learns it from a session), so use the top bar then."""
    app.click("footer.model" if "footer.model" in app.dump()["hit"] else "nav.models")
    return app.wait("the model picker with its list", lambda dump: (
        dump["state"]["page"] == "models" and dump["state"]["pages"]["models"]["options"]["state"] == "ready"
        and dump["state"]["pages"]["models"]["options"]["value"]))


def pick_model(app: App, model: str) -> None:
    """Narrow the (long) list with the filter field, then click the model's row."""
    if app.state()["pages"]["models"]["filter"] != model:
        app.click("models.filter")
        app.display.key("a", modifiers=("Control_L",))
        app.display.type_text(model)
        app.wait("the filter text", lambda dump: dump["state"]["pages"]["models"]["filter"] == model, 10)
    app.click(hit_ending(app, "models.row.", f".{model}"))
    app.wait(f"{model} picked in the list",
             lambda dump: dump["state"]["pages"]["models"]["selected"]["model"] == model, 10)


def model_session(app: App, ctx: dict) -> None:
    """(i) footer model button -> picker -> mock-model-2 for this session -> the next prompt runs on it"""
    app.new_session()
    app.submit("hello")
    app.wait("the first reply", lambda dump: mock_llm.DEFAULT_REPLY in assistant_text(dump) and idle(dump))
    if app.backend.mock.requests[-1]["model"] != mock_llm.MODEL_ID:
        raise ScenarioFailed(f"the session did not start on {mock_llm.MODEL_ID}")
    open_picker(app)
    pick_model(app, SECOND_MODEL)
    app.shot("model-picker")
    ctx["extra_shots"] = ["model-picker"]
    app.click("models.apply.session")
    app.wait("the session to switch model", lambda dump: (
        dump["state"]["backend"]["model"] == SECOND_MODEL and not dump["state"]["pages"]["models"]["applying"]))
    app.click("nav.chat")
    app.wait("back on chat", lambda dump: dump["state"]["page"] == "chat", 10)
    before = len(app.backend.mock.requests)
    app.submit("which model is this")
    app.wait("the reply on the new model", lambda dump: (
        sum(mock_llm.DEFAULT_REPLY in item.get("text", "") for item in items(dump)) >= 2 and idle(dump)))
    used = [row["model"] for row in app.backend.mock.requests[before:]]
    if used != [SECOND_MODEL]:
        raise ScenarioFailed(f"after the switch the gateway asked the model as {used}, expected [{SECOND_MODEL!r}]")


def model_default(app: App, ctx: dict) -> None:
    """(j) picker -> mock-model-2 -> Set as default -> config.yaml and /api/model/info follow"""
    open_picker(app)
    pick_model(app, SECOND_MODEL)
    app.click("models.apply.default")
    app.wait("the default to switch", lambda dump: (
        dump["state"]["pages"]["models"]["info"]["value"]["model"] == SECOND_MODEL
        and not dump["state"]["pages"]["models"]["applying"]))
    status, info = app.backend.rest("GET", "/api/model/info")
    if status != 200 or info.get("model") != SECOND_MODEL:
        raise ScenarioFailed(f"GET /api/model/info answered {status} {str(info)[:200]}")
    if SECOND_MODEL not in (app.backend.home / "config.yaml").read_text(encoding="utf-8"):
        raise ScenarioFailed("config.yaml does not name the new default model")


def settings_config(app: App, ctx: dict) -> None:
    """(k) Settings -> approvals.mode smart -> Save changes -> GET /api/config re-reads it"""
    app.click("nav.settings")
    app.wait("settings loaded", lambda dump: (
        dump["state"]["page"] == "settings" and dump["state"]["pages"]["settings"]["config"]["state"] == "ready"
        and dump["state"]["pages"]["settings"]["fields"]["state"] == "ready"))
    if app.state()["pages"]["settings"]["config"]["value"]["approvals"]["mode"] != "manual":
        raise ScenarioFailed("the test home should start with approvals.mode manual")
    app.click("settings.option.approvals.mode.smart")
    app.wait("the unsaved edit",
             lambda dump: dump["state"]["pages"]["settings"]["edits"].get("approvals.mode") == "smart", 10)
    app.click("settings.save")
    app.wait("the save to land", lambda dump: (
        not dump["state"]["pages"]["settings"]["edits"] and not dump["state"]["pages"]["settings"]["saving"]
        and dump["state"]["pages"]["settings"]["config"]["value"]["approvals"]["mode"] == "smart"))
    status, config = app.backend.rest("GET", "/api/config")
    if status != 200 or config.get("approvals", {}).get("mode") != "smart":
        raise ScenarioFailed(f"GET /api/config answered {status} with approvals={config.get('approvals')!r}"
                             if isinstance(config, dict) else f"GET /api/config answered {status} {config[:200]}")


def settings_key(app: App, ctx: dict) -> None:
    """(l) Settings -> add a provider key by typing it -> remove it; the secret never enters the dump"""
    def key_row(dump: dict, name: str) -> dict:
        return next(row for row in dump["state"]["pages"]["settings"]["keys"]["value"] if row["key"] == name)

    def leaked() -> bool:
        return KEY_SECRET in app.dump_path.read_text(encoding="utf-8")

    if app.state()["page"] != "settings":
        app.click("nav.settings")
    app.wait("the key list", lambda dump: dump["state"]["pages"]["settings"]["keys"]["state"] == "ready")
    opener = hit_ending(app, "settings.key.open.")
    name = opener.removeprefix("settings.key.open.")
    if key_row(app.dump(), name)["is_set"]:
        raise ScenarioFailed(f"{name} is already set in a fresh home")
    app.click(opener)
    app.wait("the secret field", lambda dump: dump["state"]["pages"]["settings"]["key_open"] == name, 10)
    time.sleep(0.2)  # the field takes keyboard focus on the frame after it appears
    app.display.type_text(KEY_SECRET)
    app.rect("settings.key.save", 10)  # on screen only once the field holds text
    app.shot("settings-key-typed")
    ctx["extra_shots"] = ["settings-key-typed"]
    if leaked():
        raise ScenarioFailed("the typed secret is in the state dump before saving")
    app.click("settings.key.save")
    app.wait("the key stored", lambda dump: key_row(dump, name)["is_set"]
             and not dump["state"]["pages"]["settings"]["key_open"])
    env_file = app.backend.home / ".env"
    if KEY_SECRET not in env_file.read_text(encoding="utf-8"):
        raise ScenarioFailed("the saved key is not in the profile's .env")
    if leaked():
        raise ScenarioFailed("the saved secret is in the state dump")
    status, listed = app.backend.rest("GET", "/api/env")
    if status != 200 or KEY_SECRET in json.dumps(listed):
        raise ScenarioFailed(f"GET /api/env answered {status} or returned the secret in full")
    app.shot("settings-key-set")
    ctx["extra_shots"].append("settings-key-set")
    app.click(f"settings.key.remove.{name}")
    app.wait("the key removed", lambda dump: not key_row(dump, name)["is_set"])
    if KEY_SECRET in env_file.read_text(encoding="utf-8"):
        raise ScenarioFailed("the removed key is still in the profile's .env")
    if leaked():
        raise ScenarioFailed("the secret is in the state dump after removal")
    ctx["detail"] = f"key: {name}"


def nav(app: App, ctx: dict) -> None:
    """(f) every nav page opens"""
    opened, missing = [], []
    ctx["extra_shots"] = []
    for page in NAV_PAGES:
        if f"nav.{page}" not in app.dump().get("hit", {}):
            missing.append(page)
            continue
        app.click(f"nav.{page}")
        app.wait(f"page {page}", lambda dump, page=page: dump["state"]["page"] == page, 10)
        app.shot(f"nav-{page}")
        ctx["extra_shots"].append(f"nav-{page}")
        opened.append(page)
    app.click("nav.chat")
    app.wait("back on chat", lambda dump: dump["state"]["page"] == "chat", 10)
    ctx["detail"] = f"opened: {', '.join(opened) or 'none'}" + (f"; not in the UI yet: {', '.join(missing)}"
                                                                if missing else "")
    if not opened:
        raise ScenarioFailed("no nav page is clickable")


SCENARIOS = {"boot": boot, "hello": hello, "approval": approval, "stop": stop, "switch": switch,
             "clarify": clarify, "markdown": markdown, "nav": nav, "model_session": model_session,
             "model_default": model_default, "settings_config": settings_config, "settings_key": settings_key}


def run(args) -> tuple:
    """``(passed, outcomes, timings)``; importable by ``run.py``."""
    names = [name for name in SCENARIOS if not args.only or name in args.only or name == "boot"]
    timings, outcomes = {}, []
    binary, timings["build"] = common.app_binary(build=not args.no_build, profile=args.profile)
    artifacts = common.artifacts_dir("clickthrough")
    for stale in artifacts.glob("*"):
        if stale.is_file():
            stale.unlink()
    started = time.monotonic()
    with x11.Xvfb.start(*common.SIZE) as server, harness.backend(slow_interval=args.slow_interval) as backend:
        timings["xvfb+backend_start"] = round(time.monotonic() - started, 2)
        app = App(binary, backend, server, artifacts)
        ctx: dict = {}
        try:
            step = time.monotonic()
            app.start()
            timings["app_window"] = round(time.monotonic() - step, 2)
            dead = False
            for name in names:
                outcome = Outcome(name=name, title=(SCENARIOS[name].__doc__ or name).strip())
                outcomes.append(outcome)
                if dead:
                    outcome.status, outcome.detail = "skip", "the app is not usable after an earlier failure"
                    continue
                step = time.monotonic()
                ctx.pop("extra_shots", None)
                ctx.pop("detail", None)
                try:
                    SCENARIOS[name](app, ctx)
                    outcome.detail = ctx.get("detail", "")
                    outcome.screenshots = [*ctx.get("extra_shots", []), name]
                    app.shot(name)
                except (ScenarioFailed, x11.X11Error, harness.HarnessError) as error:
                    outcome.status, outcome.detail = "fail", str(error)
                    with contextlib.suppress(Exception):
                        app.shot(f"{name}.FAIL")
                        outcome.screenshots = [f"{name}.FAIL"]
                    (artifacts / f"{name}.state.json").write_text(json.dumps(app.dump(), indent=1), encoding="utf-8")
                    dead = name == "boot" or (app.process is not None and app.process.poll() is not None)
                outcome.seconds = round(time.monotonic() - step, 2)
        finally:
            app.stop()
            (artifacts / "mock-requests.json").write_text(json.dumps(backend.mock.requests, indent=1),
                                                          encoding="utf-8")
    timings["total"] = round(time.monotonic() - started, 2)
    timings["artifacts"] = str(artifacts)
    return all(outcome.status == "pass" for outcome in outcomes), outcomes, timings


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("only", nargs="*", help=f"scenarios to run (default all): {', '.join(SCENARIOS)}")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--no-build", action="store_true", help="use the existing binary as is")
    parser.add_argument("--profile", default="debug", choices=("debug", "release"))
    parser.add_argument("--slow-interval", type=float, default=0.25, help="seconds per word of the slow stream")
    parser.add_argument("--json", action="store_true")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    add_arguments(parser)
    args = parser.parse_args(argv)
    if args.list:
        for name, scenario in SCENARIOS.items():
            print(f"{name:10} {(scenario.__doc__ or '').strip()}")
        return 0
    unknown = [name for name in args.only if name not in SCENARIOS]
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(unknown)}")
    try:
        passed, outcomes, timings = run(args)
    except (common.E2EError, harness.HarnessError, x11.X11Error) as error:
        print(f"clickthrough: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"ok": passed, "timings_s": timings, "scenarios": [vars(o) for o in outcomes]}, indent=2))
    else:
        for outcome in outcomes:
            print(f"  {outcome.status:5} {outcome.name:9} {outcome.seconds:6.2f}s  {outcome.title}"
                  + (f"\n        {outcome.detail}" if outcome.detail else ""))
        print(f"clickthrough: {sum(o.status == 'pass' for o in outcomes)}/{len(outcomes)} pass, "
              f"total {timings['total']}s (backend {timings['xvfb+backend_start']}s) -> {timings['artifacts']}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
