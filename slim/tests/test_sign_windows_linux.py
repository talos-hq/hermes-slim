"""RED->GREEN unit tests for Linux Windows Authenticode signing + verification (#132)."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _make_minimal_pe(*, signed: bool) -> bytes:
    pe_offset = 0x80
    buf = bytearray(0x200)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, pe_offset)
    buf[pe_offset : pe_offset + 4] = b"PE\0\0"
    opt = pe_offset + 24
    struct.pack_into("<H", buf, opt, 0x20B)  # PE32+
    dirs = opt + 112
    cert_offset = 0x180 if signed else 0
    cert_size = 64 if signed else 0
    struct.pack_into("<II", buf, dirs + 4 * 8, cert_offset, cert_size)
    return bytes(buf)


class SignWindowsLinuxTests(unittest.TestCase):
    def test_verify_tree_fails_on_planted_unsigned_pyd_and_passes_when_signed(self):
        import sign_windows_linux as swl

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "hermes-slim"
            pyd = root / "python" / "Lib" / "site-packages" / "pkg" / "_ext.pyd"
            exe = root / "python" / "python.exe"
            pyd.parent.mkdir(parents=True, exist_ok=True)
            exe.parent.mkdir(parents=True, exist_ok=True)
            exe.write_bytes(_make_minimal_pe(signed=True))
            pyd.write_bytes(_make_minimal_pe(signed=False))

            # RED case: planted unsigned .pyd MUST fail Linux verification.
            res_unsigned = swl.verify_tree(root, run_osslsigncode=False)
            self.assertFalse(res_unsigned.ok)
            self.assertEqual([p.name for p in res_unsigned.unsigned], ["_ext.pyd"])

            # GREEN case: once signed, verification passes (including mocked osslsigncode verify).
            pyd.write_bytes(_make_minimal_pe(signed=True))
            verified_paths: list[Path] = []

            def _fake_ossl(path: Path) -> tuple[bool, str]:
                verified_paths.append(path)
                return True, "Succeeded"

            res_signed = swl.verify_tree(root, run_osslsigncode=True, osslsigncode_verifier=_fake_ossl)
            self.assertTrue(res_signed.ok, res_signed.format())
            self.assertEqual(sorted(p.name for p in verified_paths), ["_ext.pyd", "python.exe"])

    def test_verify_tree_fails_on_tampered_pe_with_invalid_authenticode_digest(self):
        import sign_windows_linux as swl

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "hermes-slim"
            dll = root / "python" / "python314.dll"
            dll.parent.mkdir(parents=True, exist_ok=True)
            signed_bytes = _make_minimal_pe(signed=True)
            dll.write_bytes(signed_bytes)

            # Tamper with a byte inside the signed PE body (certificate table still present).
            tampered = bytearray(signed_bytes)
            tampered[0x40] ^= 0xFF
            dll.write_bytes(bytes(tampered))

            def _reject_tampered(path: Path) -> tuple[bool, str]:
                if path.read_bytes() != signed_bytes:
                    return False, "Signature verification: failed (HashMismatch)"
                return True, "Succeeded"

            res = swl.verify_tree(root, run_osslsigncode=True, osslsigncode_verifier=_reject_tampered)
            self.assertFalse(res.ok)
            self.assertEqual(res.unsigned, [])
            self.assertEqual(len(res.invalid), 1)
            self.assertEqual(res.invalid[0][0].name, "python314.dll")
            self.assertIn("HashMismatch", res.format())

    def test_read_catalog_unescapes_powershell_backticks_and_backslashes(self):
        import sign_windows_linux as swl

        with tempfile.TemporaryDirectory() as td:
            # read_catalog returns resolved paths; macOS tmp is a /var -> /private/var symlink.
            work = Path(td).resolve()
            target = work / "hermes-slim" / "pm-store" / "git" / "usr" / "bin" / "[.exe"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_make_minimal_pe(signed=False))
            catalog = work / "unsigned.txt"
            catalog.write_text("hermes-slim\\pm-store\\git\\usr\\bin\\`[.exe\n\n", encoding="utf-8")

            paths = swl.read_catalog(catalog)
            self.assertEqual(paths, [target])

    def test_build_jsign_command_uses_trusted_signing_host_and_rfc3161_timestamp(self):
        import sign_windows_linux as swl

        cfg = swl.TrustedSigningConfig(
            endpoint="https://eus.codesigning.azure.net/",
            account="talos-acct",
            profile="hermes-prof",
            access_token="tok-secret",
        )
        cmd = swl.build_jsign_command(cfg, [Path("/tmp/a.pyd"), Path("/tmp/b.dll")], jsign_bin="jsign")
        self.assertEqual(cmd[:2], ["jsign", "--storetype"])
        self.assertIn("TRUSTEDSIGNING", cmd)
        self.assertEqual(cmd[cmd.index("--keystore") + 1], "eus.codesigning.azure.net")
        self.assertEqual(cmd[cmd.index("--alias") + 1], "talos-acct/hermes-prof")
        self.assertEqual(cmd[cmd.index("--tsmode") + 1], "RFC3161")
        self.assertEqual(cmd[cmd.index("--tsaurl") + 1], "http://timestamp.acs.microsoft.com")
        self.assertEqual(cmd[-2:], ["/tmp/a.pyd", "/tmp/b.dll"])

    def test_missing_endpoint_or_token_fails_closed(self):
        import sign_windows_linux as swl

        with self.assertRaisesRegex(ValueError, "missing"):
            swl.TrustedSigningConfig(endpoint="", account="a", profile="p", access_token="t").validate()
        with self.assertRaisesRegex(ValueError, "missing"):
            swl.TrustedSigningConfig(endpoint="eus.codesigning.azure.net", account="a", profile="p", access_token="").validate()


if __name__ == "__main__":
    unittest.main()
