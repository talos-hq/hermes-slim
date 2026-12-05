"""Per-worker cgroup memory caps for gateway-spawned local executors.

A background executor launched by the supervised gateway runs in its own
transient ``systemd-run --user --scope`` cgroup, so an out-of-memory kill takes
down the worker instead of the gateway and its messaging control plane (see
``tools/process_registry.py`` and #70716). That scope needs a finite
``MemoryMax``, and one default is wrong in both directions:

* Ordinary workers -- shell one-liners, test runners, ffmpeg, ffprobe -- live far
  under 4 GiB, and a tight default keeps a runaway child from dragging the host
  into swap.
* A Rust compile does not. ``rustc``'s private RSS for a single crate routinely
  reaches 3-6 GiB, and a thin-LTO release build of a mid-sized workspace goes
  higher. Capped at the 4 GiB default it dies as::

      rustc invoked oom-killer: gfp_mask=0xcc0(GFP_KERNEL), order=0
      oom-kill:constraint=CONSTRAINT_MEMCG,...,oom_memcg=.../hermes-worker-proc_<id>.scope
      Memory cgroup out of memory: Killed process <pid> (rustc)

  on a host with tens of GiB free. The kernel is not short of memory; the
  worker's own ceiling is.

So the byte limit is chosen per command: a command that invokes a Rust
toolchain program gets the Rust cap, everything else keeps the default. Both are
still bounded by the enclosing cgroup's ``memory.max`` and by half of physical
RAM, and ``TERMINAL_LOCAL_MEMORY_MAX_MB`` may tighten either, so no choice here
can widen host risk beyond what the enclosing slice already allows.
"""

import logging
import os
import shlex
from pathlib import Path
from typing import Any, List, Optional

logger = logging.getLogger(__name__)

MIN_WORKER_MEMORY_MAX_BYTES = 64 * 1024 * 1024
DEFAULT_WORKER_MEMORY_MAX_BYTES = 1024 * 1024 * 1024
WORKER_MEMORY_MAX_CAP_BYTES = 4 * 1024 * 1024 * 1024
RUST_BUILD_MEMORY_MAX_CAP_BYTES = 64 * 1024 * 1024 * 1024

# Programs whose presence means "this command compiles Rust": the toolchains
# themselves, the drivers cargo shells out to, and the wrappers used on this host
# to reach them (`uv run cargo …`, `soldr cargo …`).
RUST_BUILD_PROGRAMS = frozenset(
    {
        "cargo",
        "rustc",
        "rustdoc",
        "rustup",
        "clippy-driver",
        "maturin",
        "cross",
        "nextest",
        "soldr",
        "sccache",
    }
)


def command_tokens(command: Any) -> list[str]:
    """Best-effort word split of a command line, or of an argv list.

    argv elements that carry shell syntax are split too: a scope wrapper hands
    this module ``["/bin/bash", "-lic", "set +m; cargo test"]``, and the command
    that matters only appears once that last element is tokenized.
    """
    if command is None:
        return []
    raw = [command] if isinstance(command, str) else list(command)
    tokens: list[str] = []
    for item in raw:
        text = str(item)
        if not text.strip():
            continue
        try:
            tokens.extend(shlex.split(text))
        except ValueError:
            tokens.extend(text.split())
    return tokens


def is_rust_build_command(command: Any) -> bool:
    """True when *command* invokes (or names) a Rust toolchain program.

    Deliberately generous. A false positive only raises a worker's ceiling to the
    Rust cap, which half of physical RAM and the enclosing cgroup still bound; a
    false negative is the failure this module exists to prevent -- a compile
    killed at 4 GiB.
    """
    for token in command_tokens(command):
        name = os.path.basename(token.rstrip("/"))
        if name in RUST_BUILD_PROGRAMS or name.startswith("cargo-"):
            return True
    return False


def _cgroup_memory_max() -> Optional[int]:
    """This process's cgroup-v2 ``memory.max`` in bytes, or None when unlimited/unknown.

    The worker's scope is charged to the cgroup that contains the gateway, so a
    limit here is a hard ceiling no per-worker cap may exceed.
    """
    try:
        for line in Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines():
            if line.startswith("0::"):
                relative = line.partition("::")[2].lstrip("/")
                raw_limit = (
                    (Path("/sys/fs/cgroup") / relative / "memory.max")
                    .read_text(encoding="utf-8-sig")
                    .strip()
                )
                if raw_limit.isdigit():
                    limit = int(raw_limit)
                    return limit if limit >= MIN_WORKER_MEMORY_MAX_BYTES else None
                return None
    except (OSError, ValueError):
        pass
    return None


def worker_memory_max_bytes(command: Any = None) -> int:
    """Finite per-worker cgroup limit for *command* that can never widen host risk.

    The bound is the minimum of the enclosing cgroup's ``memory.max`` and half of
    physical RAM, capped at :data:`RUST_BUILD_MEMORY_MAX_CAP_BYTES` for a Rust
    build and :data:`WORKER_MEMORY_MAX_CAP_BYTES` otherwise.
    ``TERMINAL_LOCAL_MEMORY_MAX_MB`` is honored only when it *tightens* that
    bound, so an oversized override cannot exceed the enclosing slice -- this
    composes with the local-memory-guard instead of inventing a second knob.
    """
    cap_bytes = (
        RUST_BUILD_MEMORY_MAX_CAP_BYTES
        if is_rust_build_command(command)
        else WORKER_MEMORY_MAX_CAP_BYTES
    )
    override_bound: Optional[int] = None
    override = os.getenv("TERMINAL_LOCAL_MEMORY_MAX_MB", "").strip()
    if override:
        try:
            parsed = int(override) * 1024 * 1024
        except ValueError:
            parsed = -1
        if parsed >= MIN_WORKER_MEMORY_MAX_BYTES:
            override_bound = parsed
        else:
            logger.warning(
                "Ignoring invalid TERMINAL_LOCAL_MEMORY_MAX_MB=%r; "
                "expected an integer representing at least %d MiB",
                override,
                MIN_WORKER_MEMORY_MAX_BYTES // (1024 * 1024),
            )

    candidates: list[int] = []
    cgroup_limit = _cgroup_memory_max()
    if cgroup_limit is not None:
        candidates.append(cgroup_limit)

    try:
        physical_bytes = int(os.sysconf("SC_PHYS_PAGES")) * int(
            os.sysconf("SC_PAGE_SIZE")
        )
        candidates.append(
            min(cap_bytes, max(MIN_WORKER_MEMORY_MAX_BYTES, physical_bytes // 2))
        )
    except (OSError, ValueError, TypeError):
        pass

    safe_bound = min(candidates) if candidates else DEFAULT_WORKER_MEMORY_MAX_BYTES
    return min(override_bound, safe_bound) if override_bound else safe_bound
