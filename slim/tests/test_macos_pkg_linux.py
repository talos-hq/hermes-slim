"""RED->GREEN unit tests for Linux macOS flat .pkg builder + rcodesign signing (#133)."""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
import subprocess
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
    return ET.fromstring(toc_xml), heap  # noqa: S314 -- test parses XAR TOC it just generated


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
            self.assertIn("Bom", names)
            self.assertIn("PackageInfo", names)
            self.assertIn("Payload", names)
            self.assertIn("Scripts", names)

            # Extract PackageInfo and confirm it declares the component Payload + install-location.
            pinfo_node = next(f for f in toc.findall(".//file") if f.findtext("name") == "PackageInfo")
            p_off = int(pinfo_node.findtext("data/offset"))
            p_len = int(pinfo_node.findtext("data/length"))
            pinfo_bytes = heap[p_off : p_off + p_len]
            pinfo_enc = pinfo_node.find("data/encoding")
            assert pinfo_enc is not None
            if pinfo_enc.attrib.get("style") == "application/x-gzip":
                pinfo_bytes = zlib.decompress(pinfo_bytes)
            pinfo_xml = ET.fromstring(pinfo_bytes)  # noqa: S314 -- test parses PackageInfo it just generated
            payload_elem = pinfo_xml.find("payload")
            self.assertIsNotNone(payload_elem)
            assert payload_elem is not None
            self.assertEqual(payload_elem.attrib["numberOfFiles"], "3")  # ".", zstd-darwin-arm64, zstd-darwin-x64
            self.assertGreaterEqual(int(payload_elem.attrib["installKBytes"]), 1)

            # Extract Payload (gzipped odc cpio) and confirm both zstd Mach-Os are present.
            payload_node = next(f for f in toc.findall(".//file") if f.findtext("name") == "Payload")
            pl_off = int(payload_node.findtext("data/offset"))
            pl_len = int(payload_node.findtext("data/length"))
            payload_cpio = gzip.decompress(heap[pl_off : pl_off + pl_len])
            self.assertIn(b"./zstd-darwin-arm64", payload_cpio)
            self.assertIn(b"./zstd-darwin-x64", payload_cpio)

            # Extract Bom and verify BOMStore header + block table + vars integrity.
            bom_node = next(f for f in toc.findall(".//file") if f.findtext("name") == "Bom")
            b_off = int(bom_node.findtext("data/offset"))
            b_len = int(bom_node.findtext("data/length"))
            bom_raw = heap[b_off : b_off + b_len]
            magic, ver, num_blocks, idx_off, idx_len, vars_off, vars_len = struct.unpack_from(">8sIIIIII", bom_raw, 0)
            self.assertEqual(magic, b"BOMStore")
            self.assertEqual(ver, 1)
            self.assertEqual(idx_off + idx_len, len(bom_raw))
            self.assertEqual(vars_off, 512)
            self.assertGreater(num_blocks, 0)
            # Parse variable names from BOMVars
            var_count = struct.unpack_from(">I", bom_raw, vars_off)[0]
            pos = vars_off + 4
            var_names = []
            for _ in range(var_count):
                _bid, nlen = struct.unpack_from(">IB", bom_raw, pos)
                pos += 5
                var_names.append(bom_raw[pos : pos + nlen].decode("ascii"))
                pos += nlen
            self.assertEqual(pos - vars_off, vars_len)
            self.assertEqual(set(var_names), {"BomInfo", "Paths", "HLIndex", "VIndex", "Size64"})
            self.assertIn(b"zstd-darwin-arm64\x00", bom_raw)
            self.assertIn(b"zstd-darwin-x64\x00", bom_raw)

            # Extract Distribution XML and verify hostArchitectures + version
            dist_node = next(f for f in toc.findall(".//file") if f.findtext("name") == "Distribution")
            offset = int(dist_node.findtext("data/offset"))
            length = int(dist_node.findtext("data/length"))
            dist_bytes = heap[offset : offset + length]
            dist_enc = dist_node.find("data/encoding")
            assert dist_enc is not None
            if dist_enc.attrib.get("style") == "application/x-gzip":
                dist_bytes = zlib.decompress(dist_bytes)
            dist_text = dist_bytes.decode("utf-8")
            self.assertIn('hostArchitectures="arm64,x86_64"', dist_text)
            self.assertIn('version="0.2.1"', dist_text)
            self.assertIn('>#hermes-slim-component.pkg</pkg-ref>', dist_text)
            self.assertIn('installKBytes="', dist_text)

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

            macho_cmd = bpl.build_rcodesign_macho_sign_command(
                Path(td) / "zstd-raw",
                Path(td) / "zstd-signed",
                p12_file=Path(td) / "app.p12",
                p12_password_file=Path(td) / "app.pw",
                binary_identifier="com.talos-hq.hermes-slim.zstd-darwin-arm64",
            )
            self.assertEqual(macho_cmd[:2], ["rcodesign", "sign"])
            self.assertIn("--for-notarization", macho_cmd)
            self.assertIn("--code-signature-flags", macho_cmd)
            self.assertIn("runtime", macho_cmd)
            self.assertIn("--timestamp-url", macho_cmd)
            self.assertIn("--binary-identifier", macho_cmd)

            notary_cmd = bpl.build_rcodesign_notary_command(Path(td) / "out.pkg", api_key_file=key_json)
            self.assertEqual(notary_cmd[:2], ["rcodesign", "notary-submit"])
            self.assertIn("--staple", notary_cmd)
            self.assertIn("--api-key-file", notary_cmd)

    def test_sign_macho_updates_payload_scripts_and_sha256(self):
        import build_pkg_linux as bpl

        with tempfile.TemporaryDirectory() as td:
            dist = Path(td) / "dist"
            _populate_dist(dist, version="0.2.1")
            out = Path(td) / "Hermes-Slim.pkg"
            signed_ids: list[str] = []

            def fake_sign(src: Path, dst: Path, ident: str) -> None:
                signed_ids.append(ident)
                dst.write_bytes(src.read_bytes() + b"-SIGNED")

            bpl.build_unsigned_product_pkg(dist, out, sign_macho=fake_sign)
            self.assertEqual(
                signed_ids,
                [
                    "com.talos-hq.hermes-slim.zstd-darwin-arm64",
                    "com.talos-hq.hermes-slim.zstd-darwin-x64",
                ],
            )
            toc, heap = _read_xar_toc(out)
            payload_node = next(f for f in toc.findall(".//file") if f.findtext("name") == "Payload")
            payload_cpio = gzip.decompress(
                heap[int(payload_node.findtext("data/offset")) : int(payload_node.findtext("data/offset")) + int(payload_node.findtext("data/length"))]
            )
            scripts_node = next(f for f in toc.findall(".//file") if f.findtext("name") == "Scripts")
            scripts_cpio = gzip.decompress(
                heap[int(scripts_node.findtext("data/offset")) : int(scripts_node.findtext("data/offset")) + int(scripts_node.findtext("data/length"))]
            )
            expected_bytes = b"zstd-darwin-arm64-SIGNED"
            expected_sha = hashlib.sha256(expected_bytes).hexdigest().encode("ascii")
            self.assertIn(expected_bytes, payload_cpio)
            self.assertIn(expected_bytes, scripts_cpio)
            self.assertIn(expected_sha, scripts_cpio)

    def test_posix_cksum_matches_standard_vectors_and_system_cksum(self):
        import build_pkg_linux as bpl

        self.assertEqual(bpl.posix_cksum(b""), 4294967295)
        self.assertEqual(bpl.posix_cksum(b"123456789"), 930766865)
        if shutil.which("cksum"):
            sample = b"hermes-slim-bom-checksum-test\x00\xff\x01"
            out = subprocess.run(["cksum"], input=sample, check=True, capture_output=True).stdout.decode()
            self.assertEqual(bpl.posix_cksum(sample), int(out.split()[0]))


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(shutil.which("openssl"), "openssl required")
class LeafOnlyP12Tests(unittest.TestCase):
    def test_rcodesign_p12_carries_only_the_leaf_even_when_ca_bag_is_last(self):
        """rcodesign takes the LAST cert bag as signer; an intermediate there broke the pkg signature."""
        import build_pkg_linux as bpl

        def ossl(*args: str) -> bytes:
            return subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=td).stdout

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            ossl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem",
                 "-days", "2", "-subj", "/CN=Developer ID Certification Authority/OU=G2")
            ossl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "leaf.key", "-out", "leaf.csr",
                 "-subj", "/CN=Developer ID Installer: Test (ABCDE12345)")
            ossl("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-out", "leaf.pem",
                 "-days", "2", "-set_serial", "2")
            (t / "pw").write_text("s3cret")
            ossl("pkcs12", "-export", "-inkey", "leaf.key", "-in", "leaf.pem", "-certfile", "ca.pem",
                 "-passout", "file:pw", "-out", "in.p12")

            bpl.write_leaf_only_p12(t / "in.p12", t / "pw", t / "out.p12")

            out, pw = str(t / "out.p12"), f"file:{t / 'pw'}"
            dump = bpl._openssl_pkcs12("-in", out, "-nokeys", "-passin", pw).stdout.decode()
            self.assertEqual(dump.count("BEGIN CERTIFICATE"), 1)
            self.assertIn("Developer ID Installer: Test", dump)
            keys = bpl._openssl_pkcs12("-in", out, "-nocerts", "-nodes", "-passin", pw).stdout.decode()
            self.assertIn("PRIVATE KEY", keys)
            self.assertEqual(list(t.glob("*.leaf.pem")), [])
