"""The click-through driver: the app under test, its state dump and synthetic input.

Scenarios (``clickthrough.py``, ``pages.py``) drive ``App`` and assert on its dump.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import common
import harness
import x11

STEP_TIMEOUT = 30
CLICK_SETTLE = 0.12
RECT_SETTLE = 0.07  # longer than the dump interval (50 ms)
CLICK_ATTEMPTS = 3
PRESS_TIMEOUT = 10  # for the app to report a press the X server has delivered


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

    def __init__(self, binary: Path, backend: harness.Backend, server: x11.Xvfb, artifacts: Path,
                 log_name: str = "app.log"):
        self.binary, self.backend, self.server, self.artifacts = binary, backend, server, artifacts
        self.dump_path = backend.root / "desktop-state.json"
        self.log_path = artifacts / log_name
        self.display = x11.Display(server.display)
        self.process: subprocess.Popen | None = None
        self.window = x11.Window(0, 0, 0, *common.SIZE)  # replaced by the real one in start()
        self._last_dump: dict = {}
        self.clicks_retried = 0  # presses that landed on no widget and were repeated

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

    def settled_rect(self, widget: str, timeout: float = STEP_TIMEOUT) -> list:
        """The widget's rect once two dumps a frame apart agree on it.

        A widget can be in the dump at one place and move in the next frame, when the layout
        around it is still changing (a form closing, a detail card filling in). A click at the
        first position lands on nothing; a person would not have seen the button there either.
        """
        deadline = time.monotonic() + timeout
        rect = self.rect(widget, timeout)
        while True:
            time.sleep(RECT_SETTLE)
            again = self.rect(widget, max(deadline - time.monotonic(), 0.1))
            if again == rect:
                return rect
            rect = again

    def click(self, widget: str, timeout: float = STEP_TIMEOUT) -> None:
        """Click the middle of a widget and confirm the press reached it.

        The app answers every press with a receipt in the dump: where it landed and which
        widgets were under it in the frame that was on screen. A rect is read from a dump, so
        the layout can move between the read and the press (an answer from the gateway
        arriving in between): a press that landed on no widget is repeated at the widget's
        new place, one that landed on another widget fails the scenario.

        egui hit-tests once per frame at the latest pointer position, so a click and the next
        pointer move landing in one frame are attributed to the wrong widget. No person is that
        fast; scenarios also confirm each click's effect in the model before the next input.
        """
        deadline = time.monotonic() + timeout
        for _attempt in range(CLICK_ATTEMPTS):
            x, y, width, height = self.settled_rect(widget, max(deadline - time.monotonic(), 0.1))
            seen = (self._last_dump.get("press") or {}).get("count", 0)
            self.display.click(self.window.x + round(x + width / 2), self.window.y + round(y + height / 2),
                               hold=0.05)
            press = self.wait(f"the app to see the press on {widget!r}", lambda dump: (
                dump["press"]["count"] > seen and dump["press"]), max(deadline - time.monotonic(), PRESS_TIMEOUT))
            time.sleep(CLICK_SETTLE)
            if widget in press["widgets"]:
                return
            if press["widgets"]:
                raise ScenarioFailed(f"the click on {widget!r} at {[x, y, width, height]} landed on "
                                     f"{press['widgets']} ({press['x']}, {press['y']}, frame {press['frame']})")
            self.clicks_retried += 1
        raise ScenarioFailed(f"{CLICK_ATTEMPTS} clicks on {widget!r} landed on no widget; the last at "
                             f"({press['x']}, {press['y']}) in frame {press['frame']}, aimed at {[x, y, width, height]}")

    def scroll_until(self, what: str, predicate, notches: int = 60):
        """Wheel down over the page until ``predicate(dump)`` is truthy (a widget below the fold
        has no hit id until it is scrolled into its region's viewport)."""
        window = self.dump()["window"]
        x, y = round(window["width"] * 0.6), round(window["height"] * 0.5)
        for _ in range(notches):
            if predicate(self.dump()):
                break
            self.display.scroll(self.window.x + x, self.window.y + y, 1)
            time.sleep(0.1)
        # A few notches more bring the whole widget in, not just its top edge; then let the
        # scroll animation finish so the rect a click reads is where the widget stays.
        self.display.scroll(self.window.x + x, self.window.y + y, 3)
        time.sleep(0.6)
        return self.wait(what, predicate, 2)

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


def hit_ending(app: App, prefix: str, suffix: str = "") -> str:
    """The id of the on-screen widget whose hit id starts and ends as given (its middle is data)."""
    return app.wait(f"a widget {prefix}*{suffix} on screen", lambda dump: next(
        (name for name in dump["hit"] if name.startswith(prefix) and name.endswith(suffix)), None))
