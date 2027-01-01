"""Behaviour tests for unified fork-owned `./lint` (`slim/lint.py`) + `zccache fp`.

    python -m unittest slim/tests/test_lint.py -v
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from slim import lint


class LintFingerprintTests(unittest.TestCase):
    def test_fp_hit_skips_lint_commands(self):
        ran: list[tuple[tuple[str, ...], Path]] = []
        fp_calls: list[tuple[str, ...]] = []

        def fake_fp(argv, _cwd):
            fp_calls.append(tuple(argv))
            return 1  # zccache fp exit 1 == no changes detected

        with tempfile.TemporaryDirectory() as tmp:
            rc = lint.run_lint(
                root=Path(tmp),
                runner=lambda argv, cwd: ran.append((tuple(argv), cwd)) or 0,
                fp_runner=fake_fp,
                which=lambda name: f"/bin/{name}",
            )

        self.assertEqual(rc, 0)
        self.assertEqual(ran, [])
        self.assertEqual(len(fp_calls), 1)
        self.assertIn("check", fp_calls[0])

    def test_fp_miss_runs_rust_and_python_and_marks_success(self):
        ran: list[tuple[tuple[str, ...], Path]] = []
        fp_calls: list[tuple[str, ...]] = []

        def fake_fp(argv, _cwd):
            fp_calls.append(tuple(argv))
            return 0  # zccache fp exit 0 == changes detected

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rc = lint.run_lint(
                root=root,
                runner=lambda argv, cwd: ran.append((tuple(argv), cwd)) or 0,
                fp_runner=fake_fp,
                which=lambda name: f"/bin/{name}",
            )

        self.assertEqual(rc, 0)
        self.assertEqual(len(ran), 2)
        self.assertEqual(ran[0][0], ("soldr", "lint", "rust", "--check"))
        self.assertEqual(ran[0][1], root / "slim/unpack")
        self.assertEqual(ran[1][0][-1], "slim")
        self.assertIn("mark-success", fp_calls[-1])

    def test_fp_miss_marks_failure_on_lint_error(self):
        fp_calls: list[tuple[str, ...]] = []

        def fake_fp(argv, _cwd):
            fp_calls.append(tuple(argv))
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            rc = lint.run_lint(
                root=Path(tmp),
                runner=lambda _argv, _cwd: 1,
                fp_runner=fake_fp,
                which=lambda name: f"/bin/{name}",
            )

        self.assertEqual(rc, 1)
        self.assertIn("mark-failure", fp_calls[-1])

    def test_no_cache_bypasses_fp(self):
        fp_calls: list[tuple[str, ...]] = []
        ran: list[tuple[str, ...]] = []

        with tempfile.TemporaryDirectory() as tmp:
            rc = lint.run_lint(
                root=Path(tmp),
                no_cache=True,
                runner=lambda argv, _cwd: ran.append(tuple(argv)) or 0,
                fp_runner=lambda argv, _cwd: fp_calls.append(tuple(argv)) or 1,
                which=lambda name: f"/bin/{name}",
            )

        self.assertEqual(rc, 0)
        self.assertEqual(fp_calls, [])
        self.assertEqual(len(ran), 2)

    def test_pyrighter_only_invokes_pinned_v040_wheel(self):
        ran: list[tuple[tuple[str, ...], Path]] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rc = lint.run_lint(
                root=root,
                pyrighter_only=True,
                runner=lambda argv, cwd: ran.append((tuple(argv), cwd)) or 0,
                which=lambda name: f"/bin/{name}",
            )

        self.assertEqual(rc, 0)
        self.assertEqual(len(ran), 1)
        cmd, cwd = ran[0]
        self.assertEqual(cwd, root / "slim")
        self.assertIn(lint.PYRIGHTER_WHEEL_URL, cmd)
        self.assertIn("pyrighter", cmd)
        self.assertIn("--baselinefile", cmd)
        self.assertIn("--threads", cmd)

    def test_pip_fallback_command_imports_from_its_target_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / ".cache" / "pyrighter-0.4.0"
            exe = target / "bin" / ("pyrighter.exe" if sys.platform == "win32" else "pyrighter")
            exe.parent.mkdir(parents=True)
            exe.touch()
            package = target / "pyrighter"
            package.mkdir()
            (package / "__init__.py").touch()
            (package / "pyright.py").write_text("import sys\ndef main():\n    print(sys.argv[1])\n    return 0\n")
            cmd = lint._ensure_pip_pyrighter(Path(tmp))
            assert cmd is not None
            out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=60)

        self.assertEqual((out.returncode, out.stdout.strip()), (0, "-p"), out.stderr)

    def test_python_only_runs_ruff_and_pyrighter(self):
        ran: list[tuple[tuple[str, ...], Path]] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rc = lint.run_lint(
                root=root,
                rust=False,
                python=True,
                runner=lambda argv, cwd: ran.append((tuple(argv), cwd)) or 0,
                which=lambda name: f"/bin/{name}",
            )

        self.assertEqual(rc, 0)
        self.assertEqual(len(ran), 2)
        self.assertEqual(ran[0][0][-1], "slim")
        self.assertIn(lint.PYRIGHTER_WHEEL_URL, ran[1][0])


if __name__ == "__main__":
    unittest.main()
