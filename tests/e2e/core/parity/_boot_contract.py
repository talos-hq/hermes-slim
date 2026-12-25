"""The READY-sentinel contract a desktop client reads from a backend's stdout.

``hermes serve`` prints ``HERMES_BACKEND_READY port=<N>`` (``HERMES_DASHBOARD_READY`` from older
entry points) at the start of a stdout line once its socket is bound. A client that spawns the
backend learns the port from that line and tolerates other lines around it.
"""

from __future__ import annotations

import re

_READY = re.compile(r"^HERMES_(?:BACKEND|DASHBOARD)_READY port=(\d+)", re.MULTILINE)


def desktop_parse(stdout_text: str) -> dict:
    """``{"port": N}`` when the stream so far announces a port, else ``{"error": ...}``."""
    match = _READY.search(stdout_text)
    if match is None:
        return {"error": "no READY sentinel on stdout"}
    return {"port": int(match.group(1))}
