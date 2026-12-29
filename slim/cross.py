"""What a bundle build needs to know about a target it cannot run.

A cross build (slim/build_bundle.py on Linux for any target) never executes the target's
interpreter, so the facts that interpreter would report live here: its PEP 508 marker
environment, uv's platform name for it, and where its stdlib and site-packages sit.

uv's --python-platform is not enough on its own: for x86_64-pc-windows-msvc uv evaluates
platform_machine as "x86_64", while CPython on Windows reports "AMD64", and every
requirement gated on `platform_machine == 'AMD64'` would silently drop out of the bundle.
So the build evaluates the exported markers itself (select_requirements) and hands uv a
marker-free list.

Stdlib only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

SLIM = Path(__file__).resolve().parent


class TokenKind(Enum):
    STR = "str"
    OP = "op"
    WORD = "word"


class MarkerKeyword(Enum):
    AND = "and"
    OR = "or"
    IN = "in"
    NOT = "not"

    @classmethod
    def try_parse(cls, raw: str) -> MarkerKeyword | None:
        for member in cls:
            if member.value == raw:
                return member
        return None


class MarkerOp(Enum):
    EQ = "=="
    ARBITRARY_EQ = "==="
    NE = "!="
    LT = "<"
    LE = "<="
    GT = ">"
    GE = ">="
    COMPAT = "~="
    IN = "in"
    NOT_IN = "not in"

    @classmethod
    def parse(cls, raw: str) -> MarkerOp:
        for member in cls:
            if member.value == raw:
                return member
        raise ValueError(f"bad operator {raw!r}")


class PathAlias(Enum):
    SITE_PACKAGES = "SP"
    STDLIB = "STD"


@dataclass(frozen=True)
class TargetPlatform:
    sys_platform: str
    system: str
    machine: str
    os_name: str
    uv_platform: str


@dataclass(frozen=True)
class Token:
    kind: TokenKind
    text: str


# What sys.platform, platform.system(), platform.machine(), os.name, and uv --python-platform
# report on each target. The glibc ones pin the oldest glibc the bundle supports.
_PLATFORMS: dict[str, TargetPlatform] = {
    "darwin-x64": TargetPlatform("darwin", "Darwin", "x86_64", "posix", "x86_64-apple-darwin"),
    "darwin-arm64": TargetPlatform("darwin", "Darwin", "arm64", "posix", "aarch64-apple-darwin"),
    "win32-x64": TargetPlatform("win32", "Windows", "AMD64", "nt", "x86_64-pc-windows-msvc"),
    "win32-arm64": TargetPlatform("win32", "Windows", "ARM64", "nt", "aarch64-pc-windows-msvc"),
    "linux-x64": TargetPlatform("linux", "Linux", "x86_64", "posix", "x86_64-manylinux_2_28"),
    "linux-arm64": TargetPlatform("linux", "Linux", "aarch64", "posix", "aarch64-manylinux_2_28"),
    "linux-x64-musl": TargetPlatform("linux", "Linux", "x86_64", "posix", "x86_64-unknown-linux-musl"),
}

UV_PLATFORM: dict[str, str] = {target: spec.uv_platform for target, spec in _PLATFORMS.items()}


def marker_env(target: str, python_version: str) -> dict[str, str]:
    """PEP 508 marker environment of the bundled CPython on target (python_version: X.Y.Z)."""
    spec = _PLATFORMS[target]
    return {
        "sys_platform": spec.sys_platform,
        "platform_system": spec.system,
        "platform_machine": spec.machine,
        "os_name": spec.os_name,
        "platform_python_implementation": "CPython",
        "implementation_name": "cpython",
        "implementation_version": python_version,
        "python_version": ".".join(python_version.split(".")[:2]),
        "python_full_version": python_version,
        # Kernel facts no target pins; the lock only tests them for 'android'.
        "platform_release": "",
        "platform_version": "",
        "extra": "",
    }


_TOKEN = re.compile(r"""\s*(?:(?P<str>'[^']*'|"[^"]*")|(?P<op>===|==|!=|<=|>=|~=|<|>|\(|\))|(?P<word>[A-Za-z_][A-Za-z0-9_.]*))""")
_VERSION_VARS = frozenset({"python_version", "python_full_version", "implementation_version"})


def _tokens(marker: str) -> list[Token]:
    out: list[Token] = []
    pos = 0
    while pos < len(marker.rstrip()):
        m = _TOKEN.match(marker, pos)
        if not m or m.lastgroup is None:
            raise ValueError(f"bad marker at {marker[pos:]!r}: {marker!r}")
        kind = TokenKind(m.lastgroup)
        out.append(Token(kind=kind, text=m.group(m.lastgroup)))
        pos = m.end()
    return out


def _version(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for part in text.split("."):
        m = re.match(r"\d*", part)
        parts.append(int(m.group() or 0) if m else 0)
    return tuple(parts)


def _compare_versions(left: str, op: MarkerOp, right: str) -> bool:
    if right.endswith(".*") and op in (MarkerOp.EQ, MarkerOp.NE):
        prefix = _version(right[:-2])
        return (_version(left)[:len(prefix)] == prefix) == (op is MarkerOp.EQ)
    a, b = _version(left), _version(right)
    width = max(len(a), len(b))
    a, b = a + (0,) * (width - len(a)), b + (0,) * (width - len(b))
    if op is MarkerOp.COMPAT:
        floor = _version(right)
        return a >= b and _version(left)[:len(floor) - 1] == floor[:-1]
    if op is MarkerOp.EQ:
        return a == b
    if op is MarkerOp.ARBITRARY_EQ:
        return left == right
    if op is MarkerOp.NE:
        return a != b
    if op is MarkerOp.LT:
        return a < b
    if op is MarkerOp.LE:
        return a <= b
    if op is MarkerOp.GT:
        return a > b
    if op is MarkerOp.GE:
        return a >= b
    raise ValueError(f"unsupported version operator {op!r}")


def evaluate_marker(marker: str, env: dict[str, str]) -> bool:
    """Evaluate a PEP 508 environment marker (the subset `uv export` writes) against env."""
    toks = _tokens(marker)
    pos = 0

    def peek() -> Token | None:
        return toks[pos] if pos < len(toks) else None

    def take() -> Token:
        nonlocal pos
        pos += 1
        return toks[pos - 1]

    def value() -> tuple[str, bool]:
        tok = take()
        if tok.kind is TokenKind.STR:
            return tok.text[1:-1], False
        if tok.text not in env:
            raise ValueError(f"unknown marker variable {tok.text!r} in {marker!r}")
        return env[tok.text], tok.text in _VERSION_VARS

    def comparison() -> bool:
        nxt = peek()
        if nxt is not None and nxt.kind is TokenKind.OP and nxt.text == "(":
            take()
            result = disjunction()
            closing = take()
            if closing.kind is not TokenKind.OP or closing.text != ")":
                raise ValueError(f"unbalanced parentheses in {marker!r}")
            return result
        left, left_version = value()
        op_tok = take()
        op_kw = MarkerKeyword.try_parse(op_tok.text) if op_tok.kind is TokenKind.WORD else None
        if op_kw is MarkerKeyword.NOT:
            in_tok = take()
            if in_tok.kind is not TokenKind.WORD or MarkerKeyword.try_parse(in_tok.text) is not MarkerKeyword.IN:
                raise ValueError(f"expected 'not in' in {marker!r}")
            op = MarkerOp.NOT_IN
        elif op_tok.kind is TokenKind.WORD:
            if op_kw is not MarkerKeyword.IN:
                raise ValueError(f"bad operator {op_tok.text!r} in {marker!r}")
            op = MarkerOp.IN
        else:
            op = MarkerOp.parse(op_tok.text)
        right, right_version = value()
        if op is MarkerOp.IN:
            return left in right
        if op is MarkerOp.NOT_IN:
            return left not in right
        if left_version or right_version:
            return _compare_versions(left, op, right)
        if op in (MarkerOp.EQ, MarkerOp.ARBITRARY_EQ):
            return left == right
        if op is MarkerOp.NE:
            return left != right
        return _compare_versions(left, op, right)

    def conjunction() -> bool:
        result = comparison()
        while (
            (nxt := peek()) is not None
            and nxt.kind is TokenKind.WORD
            and MarkerKeyword.try_parse(nxt.text) is MarkerKeyword.AND
        ):
            take()
            result = comparison() and result
        return result

    def disjunction() -> bool:
        result = conjunction()
        while (
            (nxt := peek()) is not None
            and nxt.kind is TokenKind.WORD
            and MarkerKeyword.try_parse(nxt.text) is MarkerKeyword.OR
        ):
            take()
            result = conjunction() or result
        return result

    result = disjunction()
    if pos != len(toks):
        raise ValueError(f"trailing tokens in marker {marker!r}")
    return result


def select_requirements(text: str, env: dict[str, str]) -> list[str]:
    """The `name==version` lines of a `uv export` requirements file that apply under env."""
    keep: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        requirement, _, marker = line.partition(";")
        if not marker.strip() or evaluate_marker(marker.strip(), env):
            keep.append(requirement.strip())
    return keep


def stdlib_dir(target: str, python_version: str) -> str:
    """The bundle-relative stdlib directory of target's CPython."""
    if target.startswith("win32"):
        return "python/Lib"
    return "python/lib/python" + ".".join(python_version.split(".")[:2])


def site_packages(target: str, python_version: str) -> str:
    return stdlib_dir(target, python_version) + "/site-packages"


def neutral(rel: str, target: str, python_version: str) -> str:
    """A bundle-relative path with the target's stdlib and site-packages prefixes made generic."""
    for prefix, alias in (
        (site_packages(target, python_version), PathAlias.SITE_PACKAGES.value),
        (stdlib_dir(target, python_version), PathAlias.STDLIB.value),
    ):
        if rel.startswith(prefix + "/"):
            return alias + rel[len(prefix):]
    return rel


def localize(key: str, target: str, python_version: str) -> str:
    """The inverse of neutral()."""
    head, _, rest = key.partition("/")
    if head == PathAlias.SITE_PACKAGES.value:
        return site_packages(target, python_version) + "/" + rest
    if head == PathAlias.STDLIB.value:
        return stdlib_dir(target, python_version) + "/" + rest
    return key


def warm_extras(target: str) -> list[str]:
    """Modules target's first launch imports beyond a Linux one (slim/warm/<target>.txt)."""
    path = SLIM / "warm" / f"{target}.txt"
    if not path.exists():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]


def warm_modules(bundle: Path, target: str, python_version: str) -> set[str]:
    """Neutral paths of the modules bundle carries bytecode for."""
    out: set[str] = set()
    for pyc in bundle.rglob("*.pyc"):
        src = pyc.parent.parent / (pyc.name.split(".", 1)[0] + ".py")
        out.add(neutral(src.relative_to(bundle).as_posix(), target, python_version))
    return out


def main() -> None:
    """Regenerate slim/warm/<target>.txt from two natively built bundles.

        python slim/cross.py warm-extras LINUX_X64_BUNDLE TARGET_BUNDLE TARGET
    """
    import argparse

    ap = argparse.ArgumentParser(description=main.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["warm-extras"])
    ap.add_argument("linux_bundle", type=Path, help="a native linux-x64 hermes-slim/ tree")
    ap.add_argument("target_bundle", type=Path, help="a native hermes-slim/ tree for TARGET")
    ap.add_argument("target", choices=sorted(UV_PLATFORM))
    ap.add_argument("--python-version", default="3.14.9")
    args = ap.parse_args()
    base = warm_modules(args.linux_bundle, "linux-x64", args.python_version)
    extra = sorted(warm_modules(args.target_bundle, args.target, args.python_version) - base)
    out = SLIM / "warm" / f"{args.target}.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        f"# Modules a {args.target} first launch imports that a linux-x64 one does not. A cross\n"
        "# build precompiles these on top of its Linux warm-up. Regenerate from native bundles:\n"
        f"#   python slim/cross.py warm-extras LINUX_X64_BUNDLE TARGET_BUNDLE {args.target}\n"
        + "".join(f"{key}\n" for key in extra),
        encoding="utf-8",
    )
    print(f"{out}: {len(extra)} modules")


if __name__ == "__main__":
    main()
