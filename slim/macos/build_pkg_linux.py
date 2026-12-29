#!/usr/bin/env python3
"""Build, sign, and notarize the universal macOS .pkg on Linux with rcodesign (#133, #223).

    python slim/macos/build_pkg_linux.py DIST_DIR OUT.pkg [--require-signing]

Produces a flat product archive (XAR containing `Distribution`,
`Resources/conclusion.txt`, and `hermes-slim-component.pkg/{Bom,PackageInfo,Payload,Scripts}`).
When `APP_P12` is provided, every Mach-O in the component Payload and Scripts (the
darwin-arm64 and darwin-x64 zstd helpers) is signed with Developer ID Application,
hardened runtime, and a secure timestamp before packaging so Apple's notary service
can inspect signed executables and issue a ticket. Then optionally signs the `.pkg`
with `INSTALLER_P12` (Developer ID Installer) via `rcodesign sign` and notarizes with
`rcodesign notary-submit --staple` when App Store Connect API key secrets are set.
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
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
SLIM = HERE.parent
if str(SLIM) not in sys.path:
    sys.path.insert(0, str(SLIM))

try:
    from slim import _env
    from slim._env import EnvKey
except ImportError:
    import _env
    from _env import EnvKey

PKG_IDENTIFIER = "com.talos-hq.hermes-slim"
PAYLOAD_INSTALL_LOCATION = "/Library/Application Support/HermesSlim"
APPLE_TIMESTAMP_URL = "http://timestamp.apple.com/ts01"
XAR_MAGIC = b"xar!"
XAR_HEADER_SIZE = 28
XAR_VERSION = 1
XAR_CKSUM_SHA1 = 1
DEFAULT_MTIME = 1700000000
BOM_TYPE_FILE = 1
BOM_TYPE_DIR = 2
BOM_HEADER_SIZE = 512
BOM_LEAF_CAPACITY = 256


class DarwinTarget(Enum):
    ARM64 = "darwin-arm64"
    X64 = "darwin-x64"


@dataclass(frozen=True)
class XarFileNode:
    name: str
    data: bytes
    compress: bool = False


@dataclass(frozen=True)
class XarDirNode:
    name: str
    children: tuple[XarNode, ...]


XarNode = XarFileNode | XarDirNode


@dataclass(frozen=True)
class NotaryApiKey:
    issuer_id: str
    key_id: str
    private_key: str

    def to_json_dict(self) -> dict[str, str]:
        return {
            "issuer_id": self.issuer_id.strip(),
            "key_id": self.key_id.strip(),
            "private_key": self.private_key.strip() + "\n",
        }


def _build_posix_crc32_table() -> tuple[int, ...]:
    table: list[int] = []
    for i in range(256):
        crc = i << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) if (crc & 0x80000000) else (crc << 1)
            crc &= 0xFFFFFFFF
        table.append(crc)
    return tuple(table)


_POSIX_CRC32_TABLE = _build_posix_crc32_table()


def posix_cksum(data: bytes) -> int:
    """POSIX `cksum` CRC-32 checksum used in Apple BOMPathInfo2 entries."""
    crc = 0
    table = _POSIX_CRC32_TABLE
    for b in data:
        crc = table[((crc >> 24) ^ b) & 0xFF] ^ ((crc << 8) & 0xFFFFFFFF)
    n = len(data)
    while n > 0:
        crc = table[((crc >> 24) ^ (n & 0xFF)) & 0xFF] ^ ((crc << 8) & 0xFFFFFFFF)
        n >>= 8
    return crc ^ 0xFFFFFFFF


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


def build_cpio_gz(root_dir: Path) -> bytes:
    """Pack root_dir into a gzipped POSIX odc CPIO archive (Apple pkgbuild Payload/Scripts format)."""
    chunks: list[bytes] = []
    ino = 1
    chunks.append(_odc_entry(".", stat.S_IFDIR | 0o755, b"", ino=ino))
    for path in sorted(root_dir.rglob("*")):
        ino += 1
        rel = "./" + path.relative_to(root_dir).as_posix()
        if path.is_dir():
            chunks.append(_odc_entry(rel, stat.S_IFDIR | 0o755, b"", ino=ino))
        elif path.is_file():
            mode = 0o755 if os.access(path, os.X_OK) else 0o644
            chunks.append(_odc_entry(rel, stat.S_IFREG | mode, path.read_bytes(), ino=ino))
    chunks.append(_odc_entry("TRAILER!!!", 0, b"", ino=0, mtime=0))
    return gzip.compress(b"".join(chunks), compresslevel=1, mtime=0)


def build_scripts_cpio_gz(scripts_dir: Path) -> bytes:
    """Pack scripts_dir into a gzipped POSIX odc CPIO archive (Apple pkgbuild Scripts format)."""
    return build_cpio_gz(scripts_dir)


class _BomStore:
    """Minimal big-endian Apple BOMStore serializer (compatible with lsbom/pkgutil/installer)."""

    def __init__(self) -> None:
        self._blocks: list[tuple[int, int]] = [(0, 0)]  # index 0 is always the null block
        self._entries = bytearray()
        self._vars: list[tuple[str, int]] = []

    def add_block(self, data: bytes) -> int:
        offset = len(self._entries)
        self._entries.extend(data)
        self._blocks.append((offset, len(data)))
        return len(self._blocks) - 1

    def add_var(self, name: str, data: bytes) -> None:
        self._vars.append((name, self.add_block(data)))

    def serialize(self) -> bytes:
        vars_buf = bytearray(struct.pack(">I", len(self._vars)))
        for name, block_id in self._vars:
            name_bytes = name.encode("ascii")
            vars_buf.extend(struct.pack(">IB", block_id, len(name_bytes)))
            vars_buf.extend(name_bytes)

        data_base = BOM_HEADER_SIZE + len(vars_buf)
        table_buf = bytearray(struct.pack(">I", len(self._blocks)))
        for raw_off, length in self._blocks:
            addr = (data_base + raw_off) if length else 0
            table_buf.extend(struct.pack(">II", addr, length))
        # Apple mkbom appends an empty 2-slot free list immediately after the block table.
        free_list = struct.pack(">IIIII", 0, 0, 0, 0, 0)

        index_offset = data_base + len(self._entries)
        index_length = len(table_buf) + len(free_list)
        header = struct.pack(
            ">8sIIIIII",
            b"BOMStore",
            1,
            len(self._blocks) - 1,
            index_offset,
            index_length,
            BOM_HEADER_SIZE,
            len(vars_buf),
        )
        header_padded = header + b"\x00" * (BOM_HEADER_SIZE - len(header))
        return header_padded + bytes(vars_buf) + bytes(self._entries) + bytes(table_buf) + free_list


def build_bom(payload_dir: Path) -> bytes:
    """Build an Apple Bill of Materials (`Bom`) describing payload_dir."""
    # BFS over the directory tree rooted at "." so parents always precede children.
    bfs_entries: list[tuple[int, int, str, Path]] = []
    queue: deque[tuple[int, str, Path]] = deque([(0, ".", payload_dir)])
    next_id = 1
    while queue:
        parent_id, name, path = queue.popleft()
        node_id = next_id
        next_id += 1
        bfs_entries.append((node_id, parent_id, name, path))
        if path.is_dir():
            for child in sorted(path.iterdir(), key=lambda p: p.name):
                if child.is_dir() or child.is_file():
                    queue.append((node_id, child.name, child))

    num_paths = len(bfs_entries)
    store = _BomStore()

    bom_info = struct.pack(">III", 1, num_paths + 1, 1 if num_paths else 0)
    if num_paths:
        bom_info += struct.pack(">IIII", 0, 0, 0, 0)
    store.add_var("BomInfo", bom_info)

    leaf_items: list[tuple[int, int]] = []
    for node_id, parent_id, name, path in bfs_entries:
        if path.is_dir():
            node_type = BOM_TYPE_DIR
            mode = stat.S_IFDIR | 0o755
            size = 0
            checksum = 0
        else:
            raw = path.read_bytes()
            node_type = BOM_TYPE_FILE
            mode = stat.S_IFREG | (0o755 if os.access(path, os.X_OK) else 0o644)
            size = len(raw)
            checksum = posix_cksum(raw)
        info2 = struct.pack(
            ">BBHHIIIIBII",
            node_type,
            1,
            3,
            mode & 0xFFFF,
            0,
            0,
            DEFAULT_MTIME,
            size,
            1,
            checksum,
            0,
        )
        info2_id = store.add_block(info2)
        info1_id = store.add_block(struct.pack(">II", node_id, info2_id))
        file_id = store.add_block(struct.pack(">I", parent_id) + name.encode("utf-8") + b"\x00")
        leaf_items.append((info1_id, file_id))

    chunks = [leaf_items[i : i + BOM_LEAF_CAPACITY] for i in range(0, len(leaf_items), BOM_LEAF_CAPACITY)]
    if len(chunks) == 1:
        chunk = chunks[0]
        leaf_data = struct.pack(">HHII", 1, len(chunk), 0, 0) + b"".join(
            struct.pack(">II", i1, bf) for i1, bf in chunk
        )
        root_child_id = store.add_block(leaf_data)
    else:
        leaf_ids: list[int] = []
        leaf_last_files: list[int] = []
        # Reserve block indices sequentially so forward/backward links can be resolved cleanly.
        first_leaf_id = len(store._blocks)
        for idx, chunk in enumerate(chunks):
            backward = (first_leaf_id + idx - 1) if idx > 0 else 0
            forward = (first_leaf_id + idx + 1) if idx + 1 < len(chunks) else 0
            leaf_data = struct.pack(">HHII", 1, len(chunk), forward, backward) + b"".join(
                struct.pack(">II", i1, bf) for i1, bf in chunk
            )
            leaf_ids.append(store.add_block(leaf_data))
            leaf_last_files.append(chunk[-1][1])
        branch_data = struct.pack(">HHII", 0, len(chunks), 0, 0) + b"".join(
            struct.pack(">II", lid, lbf) for lid, lbf in zip(leaf_ids, leaf_last_files)
        )
        root_child_id = store.add_block(branch_data)

    paths_tree = struct.pack(">4sIIIIB", b"tree", 1, root_child_id, 4096, num_paths, 0)
    store.add_var("Paths", paths_tree)

    empty_leaf = struct.pack(">HHII", 1, 0, 0, 0)
    store.add_var("HLIndex", struct.pack(">4sIIIIB", b"tree", 1, store.add_block(empty_leaf), 4096, 0, 0))
    vtree_id = store.add_block(struct.pack(">4sIIIIB", b"tree", 1, store.add_block(empty_leaf), 128, 0, 0))
    store.add_var("VIndex", struct.pack(">IIIB", 1, vtree_id, 0, 0))
    store.add_var("Size64", struct.pack(">4sIIIIB", b"tree", 1, store.add_block(empty_leaf), 4096, 0, 0))
    return store.serialize()


def _package_info_xml(version: str, *, num_files: int, install_kbytes: int) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<pkg-info format-version="2" identifier="{escape(PKG_IDENTIFIER)}" '
        f'version="{escape(version)}" install-location="{escape(PAYLOAD_INSTALL_LOCATION)}" '
        'auth="root" overwrite-permissions="true" relocate="false">\n'
        f'  <payload installKBytes="{install_kbytes}" numberOfFiles="{num_files}"/>\n'
        '  <scripts>\n'
        '    <postinstall file="./postinstall"/>\n'
        '  </scripts>\n'
        '</pkg-info>\n'
    ).encode()


def _write_xar(tree: tuple[XarNode, ...], out_path: Path) -> None:
    """Write a standard XAR 1.0 archive with SHA-1 TOC + file checksums."""
    heap = bytearray(20)  # bytes 0..20 reserved for TOC SHA-1 digest
    next_id = [1]

    def _render_node(node: XarNode) -> str:
        node_id = next_id[0]
        next_id[0] += 1
        name = escape(node.name)
        if isinstance(node, XarDirNode):
            children = "".join(_render_node(child) for child in node.children)
            return (
                f'<file id="{node_id}">'
                f'<type>directory</type>'
                f'<name>{name}</name>'
                f'<mode>0755</mode><uid>0</uid><gid>0</gid>'
                f'{children}'
                f'</file>'
            )
        raw = node.data
        encoded = zlib.compress(raw) if node.compress else raw
        style = "application/x-gzip" if node.compress else "application/octet-stream"
        offset = len(heap)
        heap.extend(encoded)
        raw_sha1 = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        enc_sha1 = hashlib.sha1(encoded, usedforsecurity=False).hexdigest()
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
    heap[0:20] = hashlib.sha1(toc_comp, usedforsecurity=False).digest()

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


def _payload_stats(payload_dir: Path) -> tuple[int, int]:
    """Return (numberOfFiles including root '.', installKBytes >= 1) for PackageInfo."""
    num_files = 1  # root "."
    total_bytes = 0
    for path in payload_dir.rglob("*"):
        if path.is_dir():
            num_files += 1
        elif path.is_file():
            num_files += 1
            total_bytes += path.stat().st_size
    return num_files, max(1, (total_bytes + 1023) // 1024)


def build_unsigned_product_pkg(
    dist: Path,
    out: Path,
    *,
    sign_macho: Callable[[Path, Path, str], None] | None = None,
) -> str:
    """Assemble the universal unsigned Hermes-Slim.pkg product archive from DIST_DIR.

    When `sign_macho(src, dst, binary_identifier)` is provided, each Mach-O zstd helper is
    signed into the component Payload before packaging, copied into `Scripts/bundles/`, and
    its `.sha256` file is regenerated from the signed bytes so `postinstall` verifies cleanly.
    """
    with tempfile.TemporaryDirectory(prefix="hermes-pkg-linux-") as td:
        root = Path(td)
        payload = root / "payload"
        scripts = root / "scripts"
        bundles = scripts / "bundles"
        payload.mkdir(parents=True)
        bundles.mkdir(parents=True)
        version = ""
        for target in (DarwinTarget.ARM64, DarwinTarget.X64):
            matches = sorted(dist.glob(f"hermes-slim-*-{target.value}.tar.zst"))
            if not matches:
                raise FileNotFoundError(f"missing {target.value} bundle in {dist}")
            archive = matches[0]
            archive_sha = archive.with_name(f"{archive.name}.sha256")
            zstd = dist / f"zstd-{target.value}"
            zstd_sha = dist / f"zstd-{target.value}.sha256"
            for required in (archive, archive_sha, zstd, zstd_sha):
                if not required.is_file():
                    raise FileNotFoundError(f"missing {required.name} in {dist}")
            for src in (archive, archive_sha):
                (bundles / src.name).write_bytes(src.read_bytes())

            payload_zstd = payload / zstd.name
            if sign_macho is not None:
                sign_macho(zstd, payload_zstd, f"{PKG_IDENTIFIER}.{zstd.name}")
                signed_bytes = payload_zstd.read_bytes()
                (bundles / zstd.name).write_bytes(signed_bytes)
                digest = hashlib.sha256(signed_bytes).hexdigest()
                (bundles / zstd_sha.name).write_text(f"{digest}  {zstd.name}\n", encoding="utf-8")
            else:
                zstd_bytes = zstd.read_bytes()
                payload_zstd.write_bytes(zstd_bytes)
                (bundles / zstd.name).write_bytes(zstd_bytes)
                (bundles / zstd_sha.name).write_bytes(zstd_sha.read_bytes())
            os.chmod(payload_zstd, 0o755)
            os.chmod(bundles / zstd.name, 0o755)

            if target is DarwinTarget.ARM64:
                version = archive.name.removeprefix("hermes-slim-").removesuffix(f"-{DarwinTarget.ARM64.value}.tar.zst")

        for name, mode in (("postinstall", 0o755), ("install.sh", 0o644)):
            src = HERE / name if name == "postinstall" else HERE.parent / name
            dst = scripts / name
            dst.write_bytes(src.read_bytes())
            os.chmod(dst, mode)

        num_files, install_kbytes = _payload_stats(payload)
        bom_bytes = build_bom(payload)
        payload_cpio_gz = build_cpio_gz(payload)
        scripts_cpio_gz = build_scripts_cpio_gz(scripts)
        distribution_xml = (
            (HERE / "distribution.xml.in")
            .read_text(encoding="utf-8")
            .replace("@VERSION@", version)
            .replace(
                'onConclusion="none">hermes-slim-component.pkg</pkg-ref>',
                f'installKBytes="{install_kbytes}" auth="Root" onConclusion="none">#hermes-slim-component.pkg</pkg-ref>',
            )
            .encode("utf-8")
        )
        conclusion_txt = (HERE / "conclusion.txt").read_bytes()
        package_info_xml = _package_info_xml(version, num_files=num_files, install_kbytes=install_kbytes)

        tree: tuple[XarNode, ...] = (
            XarFileNode(name="Distribution", data=distribution_xml, compress=True),
            XarDirNode(
                name="Resources",
                children=(
                    XarFileNode(name="conclusion.txt", data=conclusion_txt, compress=True),
                ),
            ),
            XarDirNode(
                name="hermes-slim-component.pkg",
                children=(
                    XarFileNode(name="Bom", data=bom_bytes, compress=False),
                    XarFileNode(name="PackageInfo", data=package_info_xml, compress=True),
                    XarFileNode(name="Payload", data=payload_cpio_gz, compress=False),
                    XarFileNode(name="Scripts", data=scripts_cpio_gz, compress=False),
                ),
            ),
        )
        _write_xar(tree, out)
        return version


def has_xar_signature(pkg: Path) -> bool:
    """Return True if the XAR TOC declares a `<signature>` or `<x-signature>` element."""
    raw = pkg.read_bytes()
    if len(raw) < XAR_HEADER_SIZE or raw[:4] != XAR_MAGIC:
        return False
    _, header_size, _, toc_comp_len, _, _ = struct.unpack_from(">4sHHQQI", raw, 0)
    toc_xml = zlib.decompress(raw[header_size : header_size + toc_comp_len])
    root = ET.fromstring(toc_xml)  # noqa: S314 -- parses XAR TOC generated locally by build_pkg_linux
    return root.find(".//signature") is not None or root.find(".//x-signature") is not None


def _openssl_pkcs12(*args: str) -> subprocess.CompletedProcess[bytes]:
    """Run `openssl pkcs12`, retrying with OpenSSL 3's -legacy for RC2/3DES-encoded p12s."""
    proc = subprocess.run(["openssl", "pkcs12", "-legacy", *args], capture_output=True, check=False, timeout=60)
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
    key = NotaryApiKey(issuer_id=issuer_id, key_id=key_id, private_key=private_key_pem)
    path.write_text(json.dumps(key.to_json_dict(), indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def build_rcodesign_macho_sign_command(
    src_macho: Path,
    dst_macho: Path,
    *,
    p12_file: Path,
    p12_password_file: Path,
    binary_identifier: str,
    timestamp_url: str = APPLE_TIMESTAMP_URL,
    rcodesign_bin: str = "rcodesign",
) -> list[str]:
    return [
        rcodesign_bin, "sign",
        "--p12-file", str(p12_file),
        "--p12-password-file", str(p12_password_file),
        "--for-notarization",
        "--code-signature-flags", "runtime",
        "--timestamp-url", timestamp_url,
        "--binary-identifier", binary_identifier,
        str(src_macho),
        str(dst_macho),
    ]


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


def _prepare_leaf_p12(work: Path, stem: str, p12_b64: str, p12_pw: str) -> tuple[Path, Path]:
    raw_p12 = work / f"{stem}.raw.p12"
    pw_path = work / f"{stem}.pw"
    leaf_p12 = work / f"{stem}.leaf.p12"
    raw_p12.write_bytes(base64.b64decode(p12_b64))
    pw_path.write_text(p12_pw, encoding="utf-8")
    os.chmod(raw_p12, 0o600)
    os.chmod(pw_path, 0o600)
    write_leaf_only_p12(raw_p12, pw_path, leaf_p12)
    return leaf_p12, pw_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dist", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--require-signing", action="store_true")
    args = ap.parse_args(argv)

    p12_b64 = _env.get_str(EnvKey.INSTALLER_P12).strip()
    p12_pw = _env.get_str(EnvKey.INSTALLER_P12_PASSWORD).strip()
    app_p12_b64 = _env.get_str(EnvKey.APP_P12).strip()
    app_p12_pw = _env.get_str(EnvKey.APP_P12_PASSWORD).strip()
    api_p8 = _env.get_str(EnvKey.APPLE_API_KEY_P8).strip()
    api_id = _env.get_str(EnvKey.APPLE_API_KEY_ID).strip()
    api_issuer = _env.get_str(EnvKey.APPLE_API_ISSUER).strip()

    with tempfile.TemporaryDirectory(prefix="hermes-pkg-sign-") as td:
        work = Path(td)
        sign_macho: Callable[[Path, Path, str], None] | None = None
        if app_p12_b64:
            app_leaf, app_pw = _prepare_leaf_p12(work, "app", app_p12_b64, app_p12_pw)

            def _sign_one(src: Path, dst: Path, ident: str) -> None:
                subprocess.run(
                    build_rcodesign_macho_sign_command(
                        src, dst, p12_file=app_leaf, p12_password_file=app_pw, binary_identifier=ident,
                    ),
                    check=True, timeout=300,
                )

            sign_macho = _sign_one
        elif p12_b64:
            if args.require_signing:
                print("ERROR: APP_P12 is required when --require-signing is set", file=sys.stderr)
                return 1
            print(
                "build_pkg_linux: APP_P12 unset; Mach-O payload binaries remain unsigned",
                file=sys.stderr,
            )

        unsigned = work / "unsigned.pkg"
        version = build_unsigned_product_pkg(args.dist, unsigned, sign_macho=sign_macho)

        if not p12_b64:
            if args.require_signing:
                print("ERROR: INSTALLER_P12 is required when --require-signing is set", file=sys.stderr)
                return 1
            print("build_pkg_linux: INSTALLER_P12 unset; writing an UNSIGNED package", file=sys.stderr)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_bytes(unsigned.read_bytes())
            print(f"built {args.out} ({version})")
            return 0

        installer_leaf, installer_pw = _prepare_leaf_p12(work, "installer", p12_b64, p12_pw)
        subprocess.run(
            build_rcodesign_sign_command(
                unsigned, args.out, p12_file=installer_leaf, p12_password_file=installer_pw,
            ),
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

        print(f"built and signed {args.out} ({version})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
