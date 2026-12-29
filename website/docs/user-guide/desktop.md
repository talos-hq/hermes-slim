---
sidebar_position: 3
title: "Hermes Desktop"
sidebar_label: "Desktop"
description: "The native Hermes desktop app: a Rust window onto the same agent, sessions and config as the CLI, launched with hermes desktop."
---

# Hermes Desktop

Hermes Desktop is a native window onto the **same** agent you get from the CLI and the gateway: same config, same API keys, same sessions, same skills, same memory. It is written in Rust (`apps/desktop-native`, binary `hermes-desktop`) and attaches to the local gateway, so a session you start in the app can be resumed in the terminal and the other way round.

:::note The Electron app is gone
Earlier releases shipped an Electron app, a browser build of it (the Webapp, `hermes webapp`) and a Tauri setup installer. They were removed in favor of the native app described here. Desktop JS plugins, layout presets, the in-app updater and the Electron launch flags went with them.
:::

:::tip Which interface is which?
Hermes ships several front ends that all talk to the same agent and share state:

- **Desktop app** (this page): `hermes desktop`.
- **CLI** (`hermes`) and **[TUI](./tui.md)** (`hermes --tui`): terminal interfaces.
- **[Web Dashboard](./features/web-dashboard.md)** (`hermes dashboard`): the browser admin panel.

You can start a session in one and resume it in another.
:::

## Install

Install Hermes with the [installation instructions](../getting-started/installation.md), then run:

```bash
hermes desktop
```

`hermes desktop` (alias `hermes gui`) looks for the app in this order:

1. A prebuilt `hermes-desktop` next to the install's `hermes` launcher: `bin/` or `tools/hermes-desktop/` of a bundle. It is launched as it is.
2. The checkout's own build at `apps/desktop-native/target/release/hermes-desktop`, when it is newer than the crate's sources.
3. A fresh build. Hermes runs `soldr cargo build --release --locked` in `apps/desktop-native`. This needs [soldr](https://pypi.org/project/soldr/) on `PATH` (`pip install soldr`); it pins the Rust toolchain and caches the build. The first build takes several minutes.

When there is no binary and none can be built, the command says which of these is missing and exits with status 1.

To have the installer build the app as part of setup, pass `--include-desktop` (`-IncludeDesktop` on Windows) to the install script.

## What is in the app

- **Chat** with streaming answers, Markdown rendering, copy, and a transcript that stays pinned to the newest output.
- **Approvals and clarifying questions** answered in place, with the same choices the CLI offers.
- **Sessions** in the sidebar: start a new one, switch between them, pick up one from the CLI or a messaging platform.
- **Pages** for the rest of the agent (models, settings and others). Pages are added one at a time; one that is not built yet says so.

The app holds no state of its own beyond its window. Config lives in `config.yaml`, secrets in `.env` and sessions in the session store, exactly as for the CLI.

### Subagent models and limits

Delegation is configured in `config.yaml` (`delegation.*`), as for the CLI. See [Configuration](./configuration.md).

## CLI reference: `hermes desktop`

```
hermes desktop [--skip-build | --force-build] [--build-only] [--cwd DIR]
```

| Flag | Effect |
|---|---|
| `--skip-build` | Never compile. Launch the binary that exists, or fail when there is none. |
| `--force-build` | Rebuild the checkout's binary with soldr before launching, even when it is current. |
| `--build-only` | Build (when needed) and exit without opening a window. |
| `--cwd DIR` | Working directory for the gateway and new sessions. Defaults to the directory you ran the command from. |

The global `--profile` flag selects the profile the app opens: `hermes --profile work desktop`.

Hermes starts the app with three environment variables, each kept as it is when already set:

| Variable | Value |
|---|---|
| `HERMES_DESKTOP_HERMES` | The `hermes` executable of this install. |
| `HERMES_DESKTOP_PYTHON` | The Python interpreter of this install. The app runs `<python> -m hermes_cli.main` with it. |
| `HERMES_DESKTOP_CWD` | The working directory (`--cwd`). |

On Linux, a launch from a terminal installs `$XDG_DATA_HOME/applications/com.nousresearch.hermes.desktop` (by default under `~/.local/share/applications/`) and its icon, so Hermes appears in the application menu. To keep a hand-edited entry, turn the refresh off; a missing entry is still created:

```bash
hermes config set desktop.manage_launcher_entry false
```

### Settings in `config.yaml`

The gateway reads these for the app:

- `desktop.repo_scan_enabled`, `desktop.repo_scan_roots`, `desktop.repo_scan_exclude_paths`: whether and where the gateway scans for Git repositories to list as projects, and which folders it skips.
- `desktop.auto_continue.*`: whether a turn cut short by a crash is re-submitted when its session is resumed.

Two keys the Electron app honored are kept in `config.yaml` but the native app does not read them yet: `desktop.font_family` (chat and UI font) and `display.resume_last_session` (reopen the last chat on start).

## Connecting to a remote backend

By default the app attaches to the gateway on this machine (`hermes gateway attach`). To use a gateway that is already running somewhere else, give the app its WebSocket URL and a single-use ticket before launch:

```bash
export HERMES_DESKTOP_GATEWAY_URL=ws://host:port/...
export HERMES_DESKTOP_GATEWAY_TICKET=...
hermes desktop
```

The ticket is consumed by the first connection, so this reaches the gateway once; a reconnect attaches locally again. For day-to-day remote use, run Hermes on the remote machine and use the CLI over SSH, or see [Connect Hermes Desktop to a remote gateway](./multi-connection-desktop.md).

### Security notes

A gateway reachable from another machine must sit behind authentication. See [Webapp Authentication](./features/webapp-auth.md) for the sign-in gate the gateway listener offers, and never expose the listener to an untrusted network without it.

## Use the Desktop workspace from a browser

The browser build of the old app (the Webapp) is no longer produced: `hermes webapp --build-only` and an update do not build it. A gateway that already has a Webapp bundle, or a package that supplies one, still serves it. For a browser interface, use the [Web Dashboard](./features/web-dashboard.md).

## Updating

`hermes update` updates the agent. When the checkout has a built desktop app and its sources changed, the update rebuilds it with soldr. On a machine without soldr the update keeps the previous binary and says so; `hermes desktop` then launches that binary with a warning that it is older than its sources.

## Uninstalling

`hermes uninstall --gui` removes the desktop build (`apps/desktop-native/target`), anything left from the old Electron app (`apps/desktop`), and the Linux application-menu entry. The agent, your config and your chats stay. `hermes uninstall` and `hermes uninstall --full` remove the agent too. Add `--dry-run` to list what would be removed.

## Building from source

Work on the app in `apps/desktop-native`. Always go through soldr, never bare `cargo`:

```bash
cd apps/desktop-native
soldr cargo build --release --locked
soldr cargo test
soldr cargo clippy --all-targets -- -D warnings
soldr cargo fmt --check
```

`just desktop` builds and launches, `just desktop-build` only builds, and `just test-rust` runs the crate's tests. The crate's `README.md` describes its architecture, how to add a page, and the test hooks (`--fixture`, `--screenshot`, `--probe`).

## Troubleshooting

- **"Hermes Desktop is not built yet and soldr is not installed"**: install soldr (`pip install soldr`) and run `hermes desktop` again, or use an install that ships a prebuilt binary.
- **The window opens but cannot reach the agent**: run `hermes gateway status`. The app shows the same hint when attach fails.
- **The build fails**: run `soldr cargo build --release --locked` in `apps/desktop-native` to see the compiler output directly.

## See also

- [Installation](../getting-started/installation.md)
- [Updating](../getting-started/updating.md)
- [CLI commands](../reference/cli-commands.md)
