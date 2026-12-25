"""Where the browser-hosted Desktop's renderer bundle lives.

The browser surface shares Hermes' hardened dashboard server; this module owns only the
separate renderer artifact. Hermes used to compile it from the Electron app's sources and no
longer can (they left the repository), so a bundle is now either supplied by a packager or left
over from an earlier release.
"""

from __future__ import annotations

import os
from pathlib import Path

# Written into a bundle by releases whose `hermes update` could not rebuild it, so the gateways
# serving it report the Webapp unavailable instead of serving it against the updated backend.
STALE_MARKER = ".hermes-stale"
# A packaged bundle, like HERMES_WEB_DIST for the dashboard: Hermes serves it as it is.
DIST_ENV = "HERMES_WEBAPP_DIST"


class WebappBuildError(RuntimeError):
    """The browser-hosted Desktop renderer could not be prepared."""


def packaged_webapp_dist() -> Path | None:
    """The bundle :data:`DIST_ENV` names, or None."""
    value = os.environ.get(DIST_ENV)
    return Path(value).expanduser() if value else None


def webapp_dist_dir(project_root: Path) -> Path:
    return packaged_webapp_dist() or project_root / "apps" / "desktop" / "dist-webapp"


def webapp_bundle_stale(dist: Path) -> bool:
    """Whether the bundle in *dist* is marked out of date (:data:`STALE_MARKER`)."""
    return (Path(dist) / STALE_MARKER).is_file()


def prepare_webapp_renderer(project_root: Path, *, force: bool = False, skip_build: bool = False) -> Path:
    """Return the browser renderer to serve, or say why there is none.

    Hermes no longer builds it: the renderer was the Electron app's, and its sources left the
    repository with that app. What remains is a bundle a packager supplies (:data:`DIST_ENV`) or
    one an earlier release built into this install and that is not marked out of date.
    """
    dist = webapp_dist_dir(project_root.resolve())
    source = DIST_ENV if packaged_webapp_dist() is not None else "an earlier release"
    if force:
        raise WebappBuildError(
            f"The Webapp renderer cannot be rebuilt: Hermes no longer ships its sources (looked in {dist})")
    if not (dist / "index.html").is_file() or (not skip_build and webapp_bundle_stale(dist)):
        raise WebappBuildError(
            f"No current Webapp renderer exists at {dist}, and Hermes no longer builds one: its sources left "
            f"with the Electron desktop app. Use `hermes desktop` or `hermes dashboard`")
    print(f"→ Using the Hermes Webapp renderer from {source}: {dist}")
    return dist
