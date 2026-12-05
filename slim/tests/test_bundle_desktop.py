"""Hermes Slim bundles must ship the Desktop/Webapp/Dashboard/TUI sources and bind Desktop launches
to the bundle's own runtime so `hermes desktop` and `hermes webapp` work after install.

    python -m unittest slim/tests/test_bundle_desktop.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SLIM_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = SLIM_DIR.parent
sys.path.insert(0, str(SLIM_DIR))

import build_bundle


def _stage_app_like_build_bundle(dest_app: Path) -> None:
    """Stage app/ using build_bundle's own app-staging function (or its legacy inline filter)."""
    stage_fn = getattr(build_bundle, "stage_app_sources", None)
    if stage_fn is not None:
        stage_fn(REPO_ROOT, dest_app)
        return
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT, capture_output=True, check=True,
    ).stdout
    for rel in tracked.decode().split("\0"):
        if not rel or rel.split("/", 1)[0] in build_bundle.APP_EXCLUDE:
            continue
        src = REPO_ROOT / rel
        if src.is_file():
            (dest_app / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest_app / rel, follow_symlinks=False)


class BundleDesktopInclusionTests(unittest.TestCase):
    def test_staged_app_includes_desktop_frontend_and_all_locked_workspaces(self):
        with tempfile.TemporaryDirectory(prefix="hs-desktop-stage-") as tmp:
            app = Path(tmp) / "app"
            _stage_app_like_build_bundle(app)

            # Desktop, browser-hosted Webapp, Dashboard, TUI, and required icons/scripts.
            for required in (
                "apps/desktop/package.json",
                "apps/desktop/scripts/build.mjs",
                "apps/desktop/scripts/build-webapp.mjs",
                "apps/desktop/electron-builder.config.cjs",
                "apps/shared/package.json",
                "web/package.json",
                "ui-tui/package.json",
                "ui-tui/packages/hermes-ink/package.json",
                "package.json",
                "package-lock.json",
                "scripts/build/desktop.mjs",
                "scripts/build/webapp.mjs",
                "scripts/build/node-deps.mjs",
                "scripts/build/freshness.mjs",
            ):
                self.assertTrue((app / required).is_file(), f"missing {required} in staged Slim app/")

            self.assertTrue((app / "assets").is_dir(), "missing assets/ in staged Slim app/")

            # Every workspace link declared in package-lock.json must have its package.json so npm ci works.
            lock = json.loads((REPO_ROOT / "package-lock.json").read_text(encoding="utf-8"))
            workspace_dirs = sorted({
                entry["resolved"]
                for entry in lock.get("packages", {}).values()
                if entry.get("link") and entry.get("resolved")
            })
            for ws in workspace_dirs:
                self.assertTrue(
                    (app / ws / "package.json").is_file(),
                    f"locked workspace manifest {ws}/package.json missing from staged Slim app/",
                )

            # Non-runtime repo directories remain excluded.
            for excluded in (".git", ".github", "website", "tests", "evals", "docker", "nix", "contributors"):
                self.assertFalse((app / excluded).exists(), f"{excluded}/ should stay excluded")

    def test_hermes_desktop_finds_sources_in_staged_slim_app(self):
        with tempfile.TemporaryDirectory(prefix="hs-desktop-cmd-") as tmp:
            root = Path(tmp)
            app = root / "app"
            _stage_app_like_build_bundle(app)
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
            env.update(PYTHONPATH=str(app), HERMES_SLIM="1", HERMES_HOME=str(root / "home"))
            self._skip_without_runtime_deps(app, env)
            # --skip-build avoids downloading npm/Electron in this unit test, while still exercising
            # cmd_gui's source discovery gate before the skip-build check.
            proc = subprocess.run(
                [sys.executable, str(app / "hermes"), "desktop", "--skip-build"],
                env=env, capture_output=True, text=True, timeout=60, check=False,
            )
            combined = proc.stdout + proc.stderr
            self.assertNotIn("Desktop GUI source not found", combined)
            self.assertIn("no packaged desktop app was found", combined)

    def _skip_without_runtime_deps(self, app: Path, env: dict) -> None:
        """slim/tests run on a bare runner python; the CLI's third-party deps ship in the bundle.

        Skip only when the missing module is third-party; a missing first-party module is a
        staging regression and must fail.
        """
        probe = subprocess.run(
            [sys.executable, "-c", "import hermes_cli.main"],
            env=env, capture_output=True, text=True, timeout=60, check=False,
        )
        if probe.returncode == 0:
            return
        missing = re.search(r"No module named '([^'.]+)", probe.stderr)
        if missing and not (app / missing.group(1)).exists() and not (app / f"{missing.group(1)}.py").exists():
            self.skipTest(f"{sys.executable} lacks Hermes runtime dependency {missing.group(1)!r}")

    def test_launchers_bind_desktop_backend_to_slim_bundle(self):
        with tempfile.TemporaryDirectory(prefix="hs-desktop-launcher-") as tmp:
            # Resolve up front: macOS tmp is /var -> /private/var and the launcher keeps the path it was run by.
            bundle = Path(tmp).resolve() / "hermes-slim"
            (bundle / "python" / "bin").mkdir(parents=True)
            (bundle / "app").mkdir(parents=True)
            build_bundle.write_launchers(bundle, windows=False)
            build_bundle.write_launchers(bundle, windows=True)

            # Run the POSIX launcher against a stub python3 to inspect exported Desktop env vars.
            stub = bundle / "python" / "bin" / "python3"
            stub.write_text(
                "#!/bin/sh\n"
                'printf "HERMES=%s\\nPYTHON=%s\\nSLIM=%s\\n" '
                '"$HERMES_DESKTOP_HERMES" "$HERMES_DESKTOP_PYTHON" "$HERMES_SLIM"\n'
            )
            stub.chmod(0o755)
            out = subprocess.run(
                [str(bundle / "bin" / "hermes"), "desktop"],
                capture_output=True, text=True, check=True,
                env={k: v for k, v in os.environ.items()
                     if k not in ("HERMES_DESKTOP_HERMES", "HERMES_DESKTOP_PYTHON", "HERMES_SLIM")},
            ).stdout
            self.assertIn(f"HERMES={bundle.resolve() / 'bin' / 'hermes'}\n", out)
            self.assertIn(f"PYTHON={bundle.resolve() / 'python' / 'bin' / 'python3'}\n", out)
            self.assertIn("SLIM=1\n", out)

            win_launcher = (bundle / "bin" / "hermes.cmd").read_text(encoding="utf-8")
            self.assertIn("HERMES_DESKTOP_HERMES=%HS_ROOT%\\bin\\hermes.cmd", win_launcher)
            self.assertIn("HERMES_DESKTOP_PYTHON=%HS_ROOT%\\python\\python.exe", win_launcher)

    def test_linux_desktop_entry_recognizes_relocatable_slim_launcher(self):
        from unittest import mock

        if str(build_bundle.REPO) not in sys.path:
            sys.path.insert(0, str(build_bundle.REPO))
        from hermes_cli import linux_desktop_entry

        with tempfile.TemporaryDirectory(prefix="hs-desktop-entry-") as td:
            td_path = Path(td)
            bundle = td_path / "hermes-slim" / "current"
            app = bundle / "app"
            (app / "apps" / "desktop" / "release" / "linux-unpacked").mkdir(parents=True)
            (app / "apps" / "desktop" / "package.json").write_text("{}\n", encoding="utf-8")
            (app / "apps" / "desktop" / "release" / "linux-unpacked" / "Hermes").write_text("", encoding="utf-8")
            build_bundle.write_launchers(bundle, windows=False)
            link = td_path / "home" / ".local" / "bin" / "hermes"
            link.parent.mkdir(parents=True)
            link.symlink_to(bundle / "bin" / "hermes")

            self.assertTrue(linux_desktop_entry._wrapper_targets_checkout(link, app))
            self.assertIs(linux_desktop_entry._can_serve_desktop(str(link)), True)
            with mock.patch.dict(os.environ, {"HERMES_SLIM": "1"}):
                self.assertEqual(linux_desktop_entry._desktop_argv_tail(app), ["desktop"])

    def test_slim_relaunch_prefers_bundle_launcher_over_upstream_on_path(self):
        with tempfile.TemporaryDirectory(prefix="hs-coexist-") as td:
            td_path = Path(td)
            bundle = td_path / "hermes-slim" / "current"
            app = bundle / "app"
            (bundle / "python" / "bin").mkdir(parents=True)
            py_wrap = bundle / "python" / "bin" / "python3"
            py_wrap.write_text(f'#!/bin/sh\nexec "{os.path.abspath(sys.executable)}" "$@"\n', encoding="utf-8")
            py_wrap.chmod(0o755)
            _stage_app_like_build_bundle(app)
            build_bundle.write_launchers(bundle, windows=False)

            upstream_bin = td_path / "upstream" / "bin"
            upstream_bin.mkdir(parents=True)
            upstream_hermes = upstream_bin / "hermes"
            upstream_hermes.write_text("#!/bin/sh\necho UPSTREAM\n", encoding="utf-8")
            upstream_hermes.chmod(0o755)

            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
            env["PATH"] = f"{upstream_bin}:{env.get('PATH', '')}"
            env["HERMES_HOME"] = str(td_path / "home")
            out = subprocess.run(
                [
                    str(bundle / "python" / "bin" / "python3"),
                    "-c",
                    "from hermes_cli.relaunch import resolve_hermes_bin; print(resolve_hermes_bin())",
                ],
                env=dict(env, PYTHONPATH=str(app), HERMES_SLIM="1"),
                cwd=td_path,
                capture_output=True, text=True, check=True, timeout=60,
            ).stdout.strip()
            self.assertEqual(Path(out).resolve(), (bundle / "bin" / "hermes").resolve())


if __name__ == "__main__":
    unittest.main()
