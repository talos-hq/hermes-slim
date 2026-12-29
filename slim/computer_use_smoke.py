#!/usr/bin/env python3
"""Computer use through Hermes' own tool layer, against a real cua-driver.

Run by slim/smoke_test.py with the bundle's interpreter (PYTHONPATH=app), on a display it
prepared (Xvfb plus one X client on CI). Asserts, in order:
  1. the driver Hermes resolves is the one baked into the bundle and meets the runtime contract,
  2. the computer_use toolset is admitted (check_fn) and auto-approves by default,
  3. ``list_windows`` returns the window the caller started (``--expect-window``),
  4. ``capture`` (vision) returns a screenshot of it (inline image or the persisted file).
Prints one JSON summary line. Exit 0 = pass. No model or provider key is involved.

    python slim/computer_use_smoke.py --bundle <hermes-slim dir> [--expect-window TITLE] [--contract-only]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

try:
    from slim import _env
    from slim._env import EnvKey
except ImportError:
    import _env
    from _env import EnvKey


class CuaAction(Enum):
    LIST_WINDOWS = "list_windows"
    CAPTURE = "capture"


class CaptureMode(Enum):
    VISION = "vision"


@dataclass(frozen=True)
class RuntimeContract:
    ready: bool
    version: str | None
    raw: object

    @classmethod
    def from_raw(cls, raw: object) -> RuntimeContract:
        if isinstance(raw, Mapping):
            version = raw.get("version")
            return cls(
                ready=bool(raw.get("ready")),
                version=str(version) if version is not None else None,
                raw=raw,
            )
        return cls(ready=False, version=None, raw=raw)


@dataclass(frozen=True)
class SmokeSummary:
    ok: bool
    driver: str | None
    version: str | None
    display: str | None = None
    include_display: bool = False
    list_windows_bytes: int | None = None
    app: str | None = None
    include_app: bool = False
    screenshot: str | None = None

    def to_json_dict(self) -> dict[str, object]:
        out: dict[str, object] = {"ok": self.ok}
        if self.include_display:
            out["display"] = self.display
        out["driver"] = self.driver
        out["version"] = self.version
        if self.list_windows_bytes is not None:
            out["list_windows_bytes"] = self.list_windows_bytes
        if self.include_app:
            out["app"] = self.app
        if self.screenshot is not None:
            out["screenshot"] = self.screenshot
        return out


def _call(action: CuaAction, **args: object) -> object:
    from tools.computer_use.tool import handle_computer_use

    payload: dict[str, object] = {"action": action.value, **args}
    out = handle_computer_use(payload, session_id="slim-smoke")
    return json.loads(out) if isinstance(out, str) else out


def _app_of(listing: object, title: str) -> str | None:
    """App name of the listed window whose title contains ``title`` (capture targets apps, not titles)."""
    stack: list[object] = [listing]
    while stack:
        node = stack.pop()
        if isinstance(node, Mapping):
            node_title = str(node.get("title") or node.get("window_title") or "")
            if title in node_title:
                found = node.get("app_name") or node.get("app") or node.get("name")
                return str(found) if found is not None else None
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def _screenshot(result: object) -> str:
    """Where a capture's screenshot went: the inline image of a multimodal result (model reads images), or the
    shareable file every image capture is persisted to (text / auxiliary-vision results). ``""`` when none."""
    if isinstance(result, Mapping) and result.get("_multimodal"):
        content = result.get("content")
        parts = [
            p for p in (content if isinstance(content, list) else ())
            if isinstance(p, Mapping) and p.get("type") == "image_url"
        ]
        return "inline image" if parts else ""
    path = result.get("screenshot_path") if isinstance(result, Mapping) else None
    if isinstance(path, str) and path and Path(path).is_file() and Path(path).stat().st_size > 0:
        return path
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--expect-window", default="")
    ap.add_argument("--contract-only", action="store_true", help="stop after the driver/contract checks")
    args = ap.parse_args()

    from tools.computer_use.cua_backend_driver import (
        bundled_cua_driver_cmd,
        cua_driver_runtime_contract_status,
        resolve_cua_driver_cmd,
    )

    driver = resolve_cua_driver_cmd()
    bundled = bundled_cua_driver_cmd()
    assert driver and bundled == driver, f"resolved {driver!r}, bundled {bundled!r}"
    assert Path(driver).resolve().is_relative_to((args.bundle / "tools" / "cua-driver").resolve()), driver
    contract = RuntimeContract.from_raw(cua_driver_runtime_contract_status(driver))
    assert contract.ready, contract.raw

    from tools.computer_use.cua_backend import cua_auto_approve
    from tools.computer_use.tool import check_computer_use_requirements

    assert check_computer_use_requirements(), "computer_use toolset not admitted"
    assert cua_auto_approve(), "computer_use.auto_approve should default to true"
    if args.contract_only:
        summary = SmokeSummary(ok=True, driver=driver, version=contract.version)
        print(json.dumps(summary.to_json_dict()))
        return 0

    try:
        windows = _call(CuaAction.LIST_WINDOWS)
        text = json.dumps(windows)
        has_error = isinstance(windows, Mapping) and bool(windows.get("error"))
        assert not has_error, windows
        app: str | None = None
        if args.expect_window:
            assert args.expect_window in text, f"{args.expect_window!r} not in list_windows: {text[:2000]}"
            app = _app_of(windows, args.expect_window)
        capture = _call(CuaAction.CAPTURE, mode=CaptureMode.VISION.value, app=app)
        shot = _screenshot(capture)
        assert shot, f"capture returned no screenshot: {json.dumps(capture)[:2000]}"
    finally:
        from tools.computer_use.tool import release_computer_use_session
        release_computer_use_session("slim-smoke")
    summary = SmokeSummary(
        ok=True,
        driver=driver,
        version=contract.version,
        display=_env.get(EnvKey.DISPLAY),
        include_display=True,
        list_windows_bytes=len(text),
        app=app,
        include_app=bool(args.expect_window),
        screenshot=shot,
    )
    print(json.dumps(summary.to_json_dict()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
