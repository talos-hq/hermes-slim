---
sidebar_position: 2.5
title: "Platform Support"
description: "Which operating systems, distribution methods, and features Hermes Agent supports."
---

# Platform Support

Hermes Agent maintains support for many platforms and distribution methods, but we can't support every possible install method.

---

## Tier 1

We strive to never break installations and updates for these. Issues & regressions in Tier 1 are our first priority and take precedence over other platforms.

| OS / Architecture                                                             | Installation methods                                                                 | Notes                                                                                                                                                     |
| ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **macOS** (Apple Silicon, Intel)                                              | [`install.sh`](./installation.md#linux--macos--wsl2)                                 | Source install via `install.sh`. Run `hermes desktop` to build and launch the native Rust desktop app ([details](../user-guide/desktop.md)). |
| [**Windows 10 / 11**](../user-guide/windows-native.md) (x86_64, aarch64)      | [`install.ps1`](./installation.md#windows-native)                                    | Native Windows source install via `install.ps1`, or [WSL2](../user-guide/windows-wsl-quickstart.md). Optional dependencies have [architecture limits](../user-guide/windows-native.md). |
| **Linux / [WSL2](../user-guide/windows-wsl-quickstart.md)** (x86_64, aarch64) | [`install.sh`](./installation.md#linux--macos--wsl2)                                 | We test on the latest Ubuntu and WSL2. If your distro has glibc, systemd, and follows the Filesystem Hierarchy Standard, `install.sh` works broadly. Run `hermes desktop` for the native Rust desktop app. |
| [**Docker Container**](../user-guide/docker.md) (x86_64, aarch64)             | [`docker pull`](../user-guide/docker.md)                                             | Docker installs do not support `hermes update`. Updating is done by running a new image.                                                                  |

---

## Tier 2

These platforms are maintained in-tree only as a best effort.
Releases may break them, and we can't promise we'll fix them promptly when they break.

PRs will be accepted to fix issues with them, but they will take precedence below fixing issues with Tier 1 platforms.

| OS / Architecture              | Installation methods                                                 | Notes                                                                        |
| ------------------------------ | -------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| **Nix** (macOS, Linux, NixOS) | [Nix flake and modules](./nix-setup.md) | Nix owns runtime installation and updates. |
| **Android / [Termux](./termux.md)** (aarch64) | [Signed APT repository](./termux.md), then `pkg install hermes-agent` | Prerelease package with Python, Node, and TUI. Not built by default: only releases cut with `--with termux` (and `windows` and `macos-arm64`) update the APT channel. Run the gateway in a Termux session; Android can terminate background processes. |

### Build targets and support priority

Standalone Electron desktop bundles (macOS DMG/ZIP, Windows MSIX / Microsoft Store,
Linux AppImage, and the `Hermes-Setup` bootstrap installer) are retired and no longer
built or published. Use the source installers
([`install.sh`](./installation.md#linux--macos--wsl2) on Linux/macOS/WSL2,
[`install.ps1`](./installation.md#windows-native) on Windows) and run
`hermes desktop` for the native Rust desktop app (see
[Hermes Desktop](../user-guide/desktop.md)).

The Termux APT package is built separately on aarch64 Android; see [Termux](./termux.md).

## Unsupported

These platforms and distribution methods are **not** supported.
We suggest that you migrate to a supported distribution method or platform.
They may be broken right now, they may break more in the future.
PRs to fix them will _not_ be accepted, and any code that keeps compatibility with them may be removed at any point.

- Android / Termux on non-aarch64 devices (aarch64 is [supported](./termux.md) via our APT package)
- installs via the AUR (we might upstream patches if it helps out &lt;3)
- 32-bit x86 systems
- retired Electron desktop bundles (MSIX, DMG, AppImage, `Hermes-Setup`) — use [`install.sh`](./installation.md#linux--macos--wsl2) or [`install.ps1`](./installation.md#windows-native) with `hermes desktop` instead
- installs via `pypi` (e.g. `uv tool install hermes-agent`, `pip install hermes-agent`, etc.)
- installs via `brew` (`brew install hermes-agent`)

If you are using an unsupported distribution method, please read the [the installation guide](./installation.md) to learn how to switch to a supported one.
