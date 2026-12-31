"""The macOS floor: what install.sh accepts and what a bundle may contain (#367)."""

import os
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from slim import macos_floor

SLIM = Path(__file__).resolve().parents[1]
X86_64 = 0x01000007


def macho(minos: tuple[int, int]) -> bytes:
    command = struct.pack("<IIIIII", 0x32, 24, 1, minos[0] << 16 | minos[1] << 8, 0, 0)
    return struct.pack("<IIIIIIII", 0xFEEDFACF, X86_64, 3, 2, 1, len(command), 0, 0) + command


def fat(data: bytes) -> bytes:
    return struct.pack(">IIIIIII", 0xCAFEBABE, 1, X86_64, 3, 28, len(data), 0) + data


class BundleFloorTests(unittest.TestCase):
    def test_reports_only_binaries_newer_than_their_floor(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            node = bundle / "pm-store" / "node-26-darwin-x64" / "bin" / "node"
            wheel = bundle / "python" / "lib" / "wheel.so"
            for path in (node, wheel):
                path.parent.mkdir(parents=True)
            (bundle / "python" / "Main.class").write_bytes(b"\xca\xfe\xba\xbe" + struct.pack(">I", 61) + bytes(64))
            node.write_bytes(macho(macos_floor.NODE_FLOOR))
            wheel.write_bytes(fat(macho(macos_floor.INSTALL_FLOOR)))
            macos_floor.check(bundle)

            wheel.write_bytes(fat(macho((12, 0))))
            node.write_bytes(macho((14, 0)))
            self.assertEqual(macos_floor.too_new(bundle), [
                "pm-store/node-26-darwin-x64/bin/node needs macOS 14.0, floor is 13.5",
                "python/lib/wheel.so needs macOS 12.0, floor is 11.0",
            ])


@unittest.skipIf(os.name == "nt", "install.sh is the macOS/Linux installer")
class InstallerFloorTests(unittest.TestCase):
    def install(self, version: str) -> tuple[subprocess.CompletedProcess[str], Path]:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        commands = root / "commands"
        commands.mkdir()
        for name, body in {
            "uname": 'case "$1" in -m) echo x86_64 ;; *) echo Darwin ;; esac',
            "sw_vers": f"echo {version}",
        }.items():
            (commands / name).write_text(f"#!/bin/sh\n{body}\n")
            (commands / name).chmod(0o755)
        current = root / ".hermes-slim" / "current"
        current.mkdir(parents=True)
        (current / "keep").touch()
        env = dict(os.environ, HOME=str(root), PATH=f"{commands}:{os.environ['PATH']}")
        env.pop("HERMES_SLIM_DIR", None)
        # A missing archive stops an accepted Mac right after the platform checks.
        proc = subprocess.run(
            ["sh", str(SLIM / "install.sh"), "--archive", str(root / "none.tar.zst")],
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        return proc, current

    def test_refuses_macs_below_the_floor_and_keeps_the_working_install(self):
        major, _ = macos_floor.INSTALL_FLOOR
        for version in ("10.15.7", f"{major - 1}.9"):
            with self.subTest(version=version):
                proc, current = self.install(version)
                self.assertEqual(proc.returncode, 1)
                self.assertIn(f"needs macOS {major} or newer, this Mac has {version}", proc.stderr)
                self.assertTrue((current / "keep").exists())

    def test_warns_that_desktop_needs_the_node_floor(self):
        major, minor = macos_floor.NODE_FLOOR
        for version, warned in (("11.0", True), (f"{major}.{minor - 1}", True), (str(major), True),
                                (f"{major}.{minor}", False), ("26", False)):
            with self.subTest(version=version):
                proc, _ = self.install(version)
                self.assertIn("no such archive", proc.stderr)
                self.assertEqual(f"need macOS {major}.{minor} or newer" in proc.stderr, warned, proc.stderr)


if __name__ == "__main__":
    unittest.main()
