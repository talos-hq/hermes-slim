#!/usr/bin/env python3
"""Build, sign, and notarize the universal macOS .pkg on Linux with rcodesign (#133).

    python slim/macos/build_pkg_linux.py DIST_DIR OUT.pkg [--p12 FILE --p12-password-file FILE]
                                         [--notary-key-json FILE] [--require-signing]

Produces the same payload-less flat product archive that `pkgbuild --nopayload` +
`productbuild` produce on macOS (XAR archive containing `Distribution`,
`Resources/conclusion.txt`, and `hermes-slim-component.pkg/{PackageInfo,Scripts}`),
then optionally signs with `rcodesign sign` and notarizes with `rcodesign notary-submit --staple`.
Stdlib only.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import stat
import struct
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
PKG_IDENTIFIER = "com.talos-hq.hermes-slim"
XAR_MAGIC = b"xar!"
XAR_HEADER_SIZE = 28
XAR_VERSION = 1
XAR_CKSUM_SHA1 = 1
DEFAULT_MTIME = 1700000000


def _odc_entry(name: str, mode: int, data: bytes, *, ino: int, mtime: int = DEFAULT_MTIME) -> bytes:
    name_bytes = name.encode("utf-8") + b"\x00"
    nlink = 2 if stat.S_ISDIR(mode) else 1
    header = (
        f"070707"
        f"{0:06o}"
        f"{ino & 0o777777:06o}"
        f"{mode & 0o777777:06o}"
        f"{0:06o}"
        f"{0:06o}"
        f"{nlink:06o}"
        f"{0:06o}"
        f"{mtime:011o}"
        f"{len(name_bytes):06o}"
        f"{len(data):011o}"
    ).encode("ascii")
    return header + name_bytes + data


def build_scripts_cpio_gz(scripts_dir: Path) -> bytes:
    """Pack scripts_dir into a gzipped POSIX odc CPIO archive (Apple pkgbuild Scripts format)."""
    chunks: list[bytes] = []
    ino = 1
    chunks.append(_odc_entry(".", stat.S_IFDIR | 0o755, b"", ino=ino))
    for path in sorted(scripts_dir.rglob("*")):
        ino += 1
        rel = "./" + path.relative_to(scripts_dir).as_posix()
        if path.is_dir():
            chunks.append(_odc_entry(rel, stat.S_IFDIR | 0o755, b"", ino=ino))
        elif path.is_file():
            mode = 0o755 if os.access(path, os.X_OK) else 0o644
            chunks.append(_odc_entry(rel, stat.S_IFREG | mode, path.read_bytes(), ino=ino))
    chunks.append(_odc_entry("TRAILER!!!", 0, b"", ino=0, mtime=0))
    return gzip.compress(b"".join(chunks), compresslevel=1, mtime=0)


def _package_info_xml(version: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<pkg-info format-version="2" identifier="{escape(PKG_IDENTIFIER)}" '
        f'version="{escape(version)}" install-location="/" auth="root">\n'
        '  <scripts>\n'
        '    <postinstall file="./postinstall"/>\n'
        '  </scripts>\n'
        '</pkg-info>\n'
    ).encode()


def _write_xar(tree: list[dict[str, object]], out_path: Path) -> None:
    """Write a standard XAR 1.0 archive with SHA-1 TOC + file checksums."""
    heap = bytearray(20)  # bytes 0..20 reserved for TOC SHA-1 digest
    next_id = [1]

    def _render_node(node: dict[str, object]) -> str:
        node_id = next_id[0]
        next_id[0] += 1
        name = escape(str(node["name"]))
        if node["type"] == "directory":
            children = "".join(_render_node(child) for child in node["children"])
            return (
                f'<file id="{node_id}">'
                f'<type>directory</type>'
                f'<name>{name}</name>'
                f'<mode>0755</mode><uid>0</uid><gid>0</gid>'
                f'{children}'
                f'</file>'
            )
        raw: bytes = node["data"]  # type: ignore[assignment]
        compress = bool(node.get("compress", False))
        encoded = zlib.compress(raw) if compress else raw
        style = "application/x-gzip" if compress else "application/octet-stream"
        offset = len(heap)
        heap.extend(encoded)
        raw_sha1 = hashlib.sha1(raw).hexdigest()
        enc_sha1 = hashlib.sha1(encoded).hexdigest()
        return (
            f'<file id="{node_id}">'
            f'<type>file</type>'
            f'<name>{name}</name>'
            f'<mode>0644</mode><uid>0</uid><gid>0</gid>'
            f'<data>'
            f'<length>{len(encoded)}</length>'
            f'<offset>{offset}</offset>'
            f'<size>{len(raw)}</size>'
            f'<encoding style="{style}"/>'
            f'<extracted-checksum style="sha1">{raw_sha1}</extracted-checksum>'
            f'<archived-checksum style="sha1">{enc_sha1}</archived-checksum>'
            f'</data>'
            f'</file>'
        )

    files_xml = "".join(_render_node(n) for n in tree)
    toc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xar><toc>'
        # rcodesign's apple-xar parser requires creation-time; fixed for reproducible output.
        f'<creation-time>{time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(DEFAULT_MTIME))}</creation-time>'
        '<checksum style="sha1"><offset>0</offset><size>20</size></checksum>'
        f'{files_xml}'
        '</toc></xar>\n'
    ).encode()
    toc_comp = zlib.compress(toc_xml)
    heap[0:20] = hashlib.sha1(toc_comp).digest()

    header = struct.pack(
        ">4sHHQQI",
        XAR_MAGIC,
        XAR_HEADER_SIZE,
        XAR_VERSION,
        len(toc_comp),
        len(toc_xml),
        XAR_CKSUM_SHA1,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(header + toc_comp + bytes(heap))


def build_unsigned_product_pkg(dist: Path, out: Path) -> str:
    """Assemble the universal unsigned Hermes-Slim.pkg product archive from DIST_DIR."""
    with tempfile.TemporaryDirectory(prefix="hermes-pkg-linux-") as td:
        scripts = Path(td) / "scripts"
        bundles = scripts / "bundles"
        bundles.mkdir(parents=True)
        version = ""
        for target in ("darwin-arm64", "darwin-x64"):
            matches = sorted(dist.glob(f"hermes-slim-*-{target}.tar.zst"))
            if not matches:
                raise FileNotFoundError(f"missing {target} bundle in {dist}")
            archive = matches[0]
            archive_sha = archive.with_name(f"{archive.name}.sha256")
            zstd = dist / f"zstd-{target}"
            zstd_sha = dist / f"zstd-{target}.sha256"
            for required in (archive, archive_sha, zstd, zstd_sha):
                if not required.is_file():
                    raise FileNotFoundError(f"missing {required.name} in {dist}")
            for src in (archive, archive_sha, zstd, zstd_sha):
                dst = bundles / src.name
                dst.write_bytes(src.read_bytes())
            os.chmod(bundles / zstd.name, 0o755)
            if target == "darwin-arm64":
                version = archive.name.removeprefix("hermes-slim-").removesuffix("-darwin-arm64.tar.zst")

        for name, mode in (("postinstall", 0o755), ("install.sh", 0o644)):
            src = HERE / name if name == "postinstall" else HERE.parent / name
            dst = scripts / name
            dst.write_bytes(src.read_bytes())
            os.chmod(dst, mode)

        scripts_cpio_gz = build_scripts_cpio_gz(scripts)
        distribution_xml = (HERE / "distribution.xml.in").read_text(encoding="utf-8").replace("@VERSION@", version).encode("utf-8")
        conclusion_txt = (HERE / "conclusion.txt").read_bytes()
        package_info_xml = _package_info_xml(version)

        tree = [
            {"type": "file", "name": "Distribution", "data": distribution_xml, "compress": True},
            {
                "type": "directory",
                "name": "Resources",
                "children": [
                    {"type": "file", "name": "conclusion.txt", "data": conclusion_txt, "compress": True},
                ],
            },
            {
                "type": "directory",
                "name": "hermes-slim-component.pkg",
                "children": [
                    {"type": "file", "name": "PackageInfo", "data": package_info_xml, "compress": True},
                    {"type": "file", "name": "Scripts", "data": scripts_cpio_gz, "compress": False},
                ],
            },
        ]
        _write_xar(tree, out)
        return version


def has_xar_signature(pkg: Path) -> bool:
    """Return True if the XAR TOC declares a `<signature>` or `<x-signature>` element."""
    raw = pkg.read_bytes()
    if len(raw) < XAR_HEADER_SIZE or raw[:4] != XAR_MAGIC:
        return False
    _, header_size, _, toc_comp_len, _, _ = struct.unpack_from(">4sHHQQI", raw, 0)
    toc_xml = zlib.decompress(raw[header_size : header_size + toc_comp_len])
    root = ET.fromstring(toc_xml)
    return root.find(".//signature") is not None or root.find(".//x-signature") is not None


def _openssl_pkcs12(*args: str) -> subprocess.CompletedProcess[bytes]:
    """Run `openssl pkcs12`, retrying with OpenSSL 3's -legacy for RC2/3DES-encoded p12s."""
    proc = subprocess.run(["openssl", "pkcs12", "-legacy", *args], capture_output=True, timeout=60)
    if proc.returncode:
        proc = subprocess.run(["openssl", "pkcs12", *args], capture_output=True, check=True, timeout=60)
    return proc


def write_leaf_only_p12(p12: Path, password_file: Path, out_p12: Path) -> None:
    """Re-pack the p12 with only the signing key and its own (leaf) certificate.

    rcodesign 0.29's `parse_pfx_data` keeps the LAST certificate bag as the signing
    certificate. A Developer ID Installer p12 that carries the Developer ID CA G2 after the
    leaf therefore makes rcodesign name the CA as signer: macOS then checks the
    leaf-key signature against the CA's public key ("Status: invalid signature").
    rcodesign appends the Apple issuing chain itself, so the leaf alone is sufficient.
    """
    pem = out_p12.with_suffix(".leaf.pem")
    pass_in = f"file:{password_file}"
    try:
        _openssl_pkcs12("-in", str(p12), "-clcerts", "-nodes", "-passin", pass_in, "-out", str(pem))
        os.chmod(pem, 0o600)
        _openssl_pkcs12("-export", "-in", str(pem), "-passout", pass_in, "-out", str(out_p12))
    finally:
        pem.unlink(missing_ok=True)
    os.chmod(out_p12, 0o600)


def write_notary_api_key_json(path: Path, *, issuer_id: str, key_id: str, private_key_pem: str) -> None:
    payload = {
        "issuer_id": issuer_id.strip(),
        "key_id": key_id.strip(),
        "private_key": private_key_pem.strip() + "\n",
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def build_rcodesign_sign_command(
    unsigned_pkg: Path,
    signed_pkg: Path,
    *,
    p12_file: Path,
    p12_password_file: Path,
    rcodesign_bin: str = "rcodesign",
) -> list[str]:
    return [
        rcodesign_bin, "sign",
        "--p12-file", str(p12_file),
        "--p12-password-file", str(p12_password_file),
        str(unsigned_pkg),
        str(signed_pkg),
    ]


def build_rcodesign_notary_command(
    signed_pkg: Path,
    *,
    api_key_file: Path,
    rcodesign_bin: str = "rcodesign",
) -> list[str]:
    return [
        rcodesign_bin, "notary-submit",
        "--api-key-file", str(api_key_file),
        "--staple",
        str(signed_pkg),
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dist", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--require-signing", action="store_true")
    args = ap.parse_args(argv)

    p12_b64 = os.environ.get("INSTALLER_P12", "").strip()
    p12_pw = os.environ.get("INSTALLER_P12_PASSWORD", "").strip()
    api_p8 = os.environ.get("APPLE_API_KEY_P8", "").strip()
    api_id = os.environ.get("APPLE_API_KEY_ID", "").strip()
    api_issuer = os.environ.get("APPLE_API_ISSUER", "").strip()

    with tempfile.TemporaryDirectory(prefix="hermes-pkg-sign-") as td:
        work = Path(td)
        unsigned = work / "unsigned.pkg"
        version = build_unsigned_product_pkg(args.dist, unsigned)

        if not p12_b64:
            if args.require_signing:
                print("ERROR: INSTALLER_P12 is required when --require-signing is set", file=sys.stderr)
                return 1
            print("build_pkg_linux: INSTALLER_P12 unset; writing an UNSIGNED package", file=sys.stderr)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_bytes(unsigned.read_bytes())
            print(f"built {args.out} ({version})")
            return 0

        p12_path = work / "cert.p12"
        pw_path = work / "cert.pw"
        p12_path.write_bytes(base64.b64decode(p12_b64))
        pw_path.write_text(p12_pw, encoding="utf-8")
        os.chmod(p12_path, 0o600)
        os.chmod(pw_path, 0o600)

        leaf_p12 = work / "leaf.p12"
        write_leaf_only_p12(p12_path, pw_path, leaf_p12)

        subprocess.run(
            build_rcodesign_sign_command(unsigned, args.out, p12_file=leaf_p12, p12_password_file=pw_path),
            check=True, timeout=300,
        )
        if not has_xar_signature(args.out):
            print("ERROR: signed .pkg is missing XAR signature block", file=sys.stderr)
            return 1

        if api_p8 and api_id and api_issuer:
            key_json = work / "api-key.json"
            write_notary_api_key_json(key_json, issuer_id=api_issuer, key_id=api_id, private_key_pem=api_p8)
            subprocess.run(
                build_rcodesign_notary_command(args.out, api_key_file=key_json),
                check=True, timeout=900,
            )
        elif args.require_signing:
            print("ERROR: Apple notarization API key secrets missing with --require-signing", file=sys.stderr)
            return 1

        print(f"built and signed {args.out} ({version})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
