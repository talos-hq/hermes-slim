#!/usr/bin/env python3
"""Authenticode-sign and verify a Windows bundle on Linux via jsign + osslsigncode (#132).

    python slim/sign_windows_linux.py sign   WORK/unsigned.txt
    python slim/sign_windows_linux.py verify WORK/hermes-slim [WORK/helper]

Uses Azure Trusted Signing (`--storetype TRUSTEDSIGNING`) with an OIDC token from
`az account get-access-token --resource https://codesigning.azure.net`, and verifies
every PE (.exe/.dll/.pyd) using `pe_signatures` plus `osslsigncode verify`.
Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from urllib.parse import urlparse

SLIM = Path(__file__).resolve().parent
if str(SLIM) not in sys.path:
    sys.path.insert(0, str(SLIM))

try:
    from slim import _env, pe_signatures
    from slim._env import EnvKey
except ImportError:
    import _env
    import pe_signatures
    from _env import EnvKey

DEFAULT_TSA_URL = "http://timestamp.acs.microsoft.com"
AZURE_CODESIGNING_RESOURCE = "https://codesigning.azure.net"
DEFAULT_BATCH_SIZE = 50


class SignCommand(Enum):
    SIGN = "sign"
    VERIFY = "verify"

    @classmethod
    def parse(cls, raw: str) -> SignCommand:
        for member in cls:
            if member.value == raw:
                return member
        raise ValueError(f"unknown command: {raw!r}")


def _unescape_catalog_entry(line: str) -> str:
    # build_bundle.catalog_entry escapes PowerShell wildcard characters (`[]*?) with a backtick.
    unescaped = re.sub(r"`([`\[\]*?])", r"\1", line.strip())
    return unescaped.replace("\\", "/")


def read_catalog(catalog: Path) -> list[Path]:
    base = catalog.parent
    paths: list[Path] = []
    for raw in catalog.read_text(encoding="utf-8").splitlines():
        entry = _unescape_catalog_entry(raw)
        if not entry:
            continue
        resolved = (base / entry).resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"catalog entry does not exist: {entry} (resolved: {resolved})")
        paths.append(resolved)
    return paths


@dataclass(frozen=True)
class TrustedSigningConfig:
    endpoint: str
    account: str
    profile: str
    access_token: str
    tsa_url: str = DEFAULT_TSA_URL

    def keystore_host(self) -> str:
        ep = self.endpoint.strip()
        if "://" in ep:
            parsed = urlparse(ep)
            return (parsed.hostname or "").strip()
        return ep.rstrip("/")

    def validate(self) -> None:
        missing: list[str] = []
        if not self.keystore_host():
            missing.append(EnvKey.AZURE_SIGNING_ENDPOINT.value)
        if not self.account.strip():
            missing.append(EnvKey.AZURE_SIGNING_ACCOUNT.value)
        if not self.profile.strip():
            missing.append(EnvKey.AZURE_SIGNING_PROFILE.value)
        if not self.access_token.strip():
            missing.append(EnvKey.AZURE_SIGNING_ACCESS_TOKEN.value)
        if missing:
            raise ValueError(f"missing Azure Trusted Signing settings: {', '.join(missing)}")


def build_jsign_command(
    cfg: TrustedSigningConfig,
    files: list[Path],
    *,
    jsign_bin: str = "jsign",
    java_jar: Path | None = None,
) -> list[str]:
    cfg.validate()
    if not files:
        raise ValueError("build_jsign_command requires at least one file")
    prefix = ["java", "-jar", str(java_jar)] if java_jar is not None else [jsign_bin]
    return [
        *prefix,
        "--storetype", "TRUSTEDSIGNING",
        "--keystore", cfg.keystore_host(),
        "--storepass", cfg.access_token,
        "--alias", f"{cfg.account.strip()}/{cfg.profile.strip()}",
        "--alg", "SHA-256",
        "--tsaurl", cfg.tsa_url,
        "--tsmode", "RFC3161",
        *(str(p) for p in files),
    ]


def acquire_azure_token() -> str:
    env_tok = _env.get_str(EnvKey.AZURE_SIGNING_ACCESS_TOKEN).strip()
    if env_tok:
        return env_tok
    proc = subprocess.run(
        [
            "az", "account", "get-access-token", "--resource", AZURE_CODESIGNING_RESOURCE,
            "--query", "accessToken", "-o", "tsv",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"az account get-access-token failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def sign_catalog(
    catalog: Path,
    cfg: TrustedSigningConfig,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    jsign_bin: str = "jsign",
    java_jar: Path | None = None,
) -> tuple[int, float]:
    cfg.validate()
    files = read_catalog(catalog)
    if not files:
        return 0, 0.0
    t0 = time.monotonic()
    for start in range(0, len(files), batch_size):
        batch = files[start : start + batch_size]
        cmd = build_jsign_command(cfg, batch, jsign_bin=jsign_bin, java_jar=java_jar)
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, check=False,
        )
        if proc.returncode != 0:
            # Never echo --storepass token in diagnostics.
            raise RuntimeError(
                f"jsign failed on batch {start // batch_size + 1} ({len(batch)} files): "
                f"{(proc.stderr or proc.stdout).strip()}"
            )
    elapsed = time.monotonic() - t0
    return len(files), elapsed


def _default_osslsigncode_verify(path: Path) -> tuple[bool, str]:
    proc = subprocess.run(
        ["osslsigncode", "verify", "-in", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
    )
    return proc.returncode == 0, (proc.stderr or proc.stdout).strip()


@dataclass
class VerifyResult:
    signed: list[Path] = field(default_factory=list)
    unsigned: list[Path] = field(default_factory=list)
    invalid: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unsigned and not self.invalid

    def format(self) -> str:
        lines = [
            f"windows PE verify: {'OK' if self.ok else 'FAILED'} "
            f"(signed={len(self.signed)}, unsigned={len(self.unsigned)}, invalid={len(self.invalid)})"
        ]
        for p in self.unsigned:
            lines.append(f"  [unsigned] {p}")
        for p, reason in self.invalid:
            lines.append(f"  [invalid]  {p}: {reason}")
        return "\n".join(lines)


def verify_tree(
    *roots: Path,
    run_osslsigncode: bool = True,
    osslsigncode_verifier: Callable[[Path], tuple[bool, str]] | None = None,
) -> VerifyResult:
    result = VerifyResult()
    verifier = osslsigncode_verifier or _default_osslsigncode_verify
    if run_osslsigncode and osslsigncode_verifier is None and not shutil.which("osslsigncode"):
        raise RuntimeError("osslsigncode is required on PATH for cryptographic Authenticode verification")
    for root in roots:
        if not root.exists():
            continue
        signed, unsigned = pe_signatures.scan(root)
        result.unsigned.extend(unsigned)
        for p in signed:
            if run_osslsigncode:
                ok, msg = verifier(p)
                if not ok:
                    result.invalid.append((p, msg))
                    continue
            result.signed.append(p)
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sign = sub.add_parser(SignCommand.SIGN.value, help="Sign all binaries listed in unsigned.txt with jsign")
    p_sign.add_argument("catalog", type=Path)
    p_sign.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    p_sign.add_argument("--jsign-jar", type=Path, default=None)

    p_verify = sub.add_parser(SignCommand.VERIFY.value, help="Verify Authenticode signatures under one or more directories")
    p_verify.add_argument("roots", nargs="+", type=Path)
    p_verify.add_argument("--skip-osslsigncode", action="store_true")

    args = ap.parse_args(argv)
    if SignCommand.parse(args.cmd) is SignCommand.SIGN:
        cfg = TrustedSigningConfig(
            endpoint=_env.get_str(EnvKey.AZURE_SIGNING_ENDPOINT),
            account=_env.get_str(EnvKey.AZURE_SIGNING_ACCOUNT),
            profile=_env.get_str(EnvKey.AZURE_SIGNING_PROFILE),
            access_token=acquire_azure_token(),
        )
        count, elapsed = sign_catalog(args.catalog, cfg, batch_size=args.batch_size, java_jar=args.jsign_jar)
        print(f"jsign signed {count} Windows binaries in {elapsed:.1f}s")
        return 0

    res = verify_tree(*args.roots, run_osslsigncode=not args.skip_osslsigncode)
    print(res.format())
    return 0 if res.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
