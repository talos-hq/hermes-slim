"""RED->GREEN unit tests for Linux macOS flat .pkg builder + rcodesign signing (#133)."""

from __future__ import annotations

import gzip
import hashlib
import json
import struct
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "macos"))


def _populate_dist(dist: Path, version: str = "0.2.1") -> None:
    dist.mkdir(parents=True, exist_ok=True)
    for target in ("darwin-arm64", "darwin-x64"):
        bundle = dist / f"hermes-slim-{version}-{target}.tar.zst"
        bundle.write_bytes(f"bundle-{target}".encode())
        bundle.with_name(f"{bundle.name}.sha256").write_text(
            f"{hashlib.sha256(bundle.read_bytes()).hexdigest()}  {bundle.name}\n"
        )
        zstd = dist / f"zstd-{target}"
        zstd.write_bytes(f"zstd-{target}".encode())
        zstd.with_name(f"{zstd.name}.sha256").write_text(
            f"{hashlib.sha256(zstd.read_bytes()).hexdigest()}  {zstd.name}\n"
        )


def _read_xar_toc(pkg: Path) -> tuple[ET.Element, bytes]:
    raw = pkg.read_bytes()
    magic, header_size, version, toc_comp_len, toc_uncomp_len, cksum_alg = struct.unpack_from(">4sHHQQI", raw, 0)
    assert magic == b"xar!", f"bad XAR magic: {magic!r}"
    assert version == 1
    assert cksum_alg == 1  # SHA-1
    toc_xml = zlib.decompress(raw[header_size : header_size + toc_comp_len])
    assert len(toc_xml) == toc_uncomp_len
    heap = raw[header_size + toc_comp_len :]
    return ET.fromstring(toc_xml), heap


class MacosPkgLinuxTests(unittest.TestCase):
    def test_builds_valid_xar_product_pkg_and_unsigned_fails_signature_check(self):
        import build_pkg_linux as bpl

        with tempfile.TemporaryDirectory() as td:
            dist = Path(td) / "dist"
            _populate_dist(dist, version="0.2.1")
            out = Path(td) / "Hermes-Slim.pkg"

            bpl.build_unsigned_product_pkg(dist, out)
            self.assertTrue(out.is_file())

            toc, heap = _read_xar_toc(out)
            # rcodesign (apple-xar) rejects a TOC without these required elements.
            self.assertRegex(toc.findtext("toc/creation-time") or "", r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")
            self.assertIsNotNone(toc.find("toc/checksum"))
            names = [f.findtext("name") for f in toc.findall(".//file")]
            self.assertIn("Distribution", names)
            self.assertIn("conclusion.txt", names)
            self.assertIn("hermes-slim-component.pkg", names)
            self.assertIn("PackageInfo", names)
            self.assertIn("Scripts", names)

            # Extract Distribution XML and verify hostArchitectures + version
            dist_node = next(f for f in toc.findall(".//file") if f.findtext("name") == "Distribution")
            offset = int(dist_node.findtext("data/offset"))
            length = int(dist_node.findtext("data/length"))
            dist_bytes = heap[offset : offset + length]
            if dist_node.find("data/encoding").attrib.get("style") == "application/x-gzip":
                dist_bytes = zlib.decompress(dist_bytes)
            dist_text = dist_bytes.decode("utf-8")
            self.assertIn('hostArchitectures="arm64,x86_64"', dist_text)
            self.assertIn('version="0.2.1"', dist_text)

            # Extract Scripts (gzipped odc cpio) and confirm both bundles + postinstall + install.sh
            scripts_node = next(f for f in toc.findall(".//file") if f.findtext("name") == "Scripts")
            s_off = int(scripts_node.findtext("data/offset"))
            s_len = int(scripts_node.findtext("data/length"))
            cpio_raw = gzip.decompress(heap[s_off : s_off + s_len])
            self.assertIn(b"postinstall", cpio_raw)
            self.assertIn(b"install.sh", cpio_raw)
            self.assertIn(b"bundles/hermes-slim-0.2.1-darwin-arm64.tar.zst", cpio_raw)
            self.assertIn(b"bundles/zstd-darwin-x64", cpio_raw)

            # RED->GREEN signature gate: unsigned Linux-built pkg MUST fail signature verification.
            self.assertFalse(bpl.has_xar_signature(out))

    def test_writes_app_store_connect_api_key_json_and_builds_rcodesign_commands(self):
        import build_pkg_linux as bpl

        with tempfile.TemporaryDirectory() as td:
            key_json = Path(td) / "api-key.json"
            bpl.write_notary_api_key_json(
                key_json,
                issuer_id="issuer-uuid",
                key_id="KEY12345",
                private_key_pem="-----BEGIN PRIVATE KEY-----\nTEST\n-----END PRIVATE KEY-----\n",
            )
            parsed = json.loads(key_json.read_text(encoding="utf-8"))
            self.assertEqual(parsed["issuer_id"], "issuer-uuid")
            self.assertEqual(parsed["key_id"], "KEY12345")
            self.assertIn("BEGIN PRIVATE KEY", parsed["private_key"])

            sign_cmd = bpl.build_rcodesign_sign_command(
                Path(td) / "in.pkg",
                Path(td) / "out.pkg",
                p12_file=Path(td) / "cert.p12",
                p12_password_file=Path(td) / "pw.txt",
            )
            self.assertEqual(sign_cmd[:2], ["rcodesign", "sign"])
            self.assertIn("--p12-file", sign_cmd)
            self.assertIn("--p12-password-file", sign_cmd)

            notary_cmd = bpl.build_rcodesign_notary_command(Path(td) / "out.pkg", api_key_file=key_json)
            self.assertEqual(notary_cmd[:2], ["rcodesign", "notary-submit"])
            self.assertIn("--staple", notary_cmd)
            self.assertIn("--api-key-file", notary_cmd)


if __name__ == "__main__":
    unittest.main()
