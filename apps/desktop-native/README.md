# hermes-desktop (native)

A native desktop UI for Hermes, written in Rust on the `kernal-api` gfx facade. It talks
to the same local gateway as the Electron app (`hermes gateway attach`, protocol
`hermes-gateway-v1`) and never imports `egui`, `winit` or `tokio` directly.

`kernal-api` is pinned to a git revision (forge-ci/kernal-api#782) for the chat widgets:
markdown, stick-to-bottom scrolling, the cross-thread repaint handle and clipboard copy.

## Architecture

```
src/model.rs      AppState, Action, Command and update(): pure, serde, no I/O
src/gateway/      attach.rs (runs `hermes gateway attach --json`), protocol.rs (wire
                  shapes), client.rs (the socket actor on the "hermes-gateway" thread)
src/view/         shell, sidebar, nav, chat, transcript, composer, prompts, boot and
                  pages/ (a PAGES table: one row per page, stubs for the unbuilt ones)
src/app.rs        gfx::App glue: drain worker actions, render, apply UI actions, hooks
src/theme.rs      Classic palette (dark/light), sidebar 237 px, 13 px text
src/probe.rs      --probe: the same worker and model with no window
src/tests.rs      model tests driven by recorded gateway turns in testdata/
```

Data flows one way. The view reads `AppState` and emits `Action`s; `update` applies an
action and returns `Command`s; the worker turns commands into RPCs and gateway frames
back into actions. The UI thread and the worker share nothing but two channels.

## Build, run, test

Always through `soldr` (never bare `cargo`), from `apps/desktop-native`:

```
soldr cargo build
soldr cargo run -- [--profile P] [--theme dark|light] [--size 1280x880]
soldr cargo test                                   # model + protocol tests, no window
soldr cargo clippy --all-targets -- -D warnings
soldr cargo fmt --check
```

The gateway command is `hermes` from `PATH`. Override it with `HERMES_DESKTOP_HERMES`
(an executable) or `HERMES_DESKTOP_PYTHON` (runs `<python> -m hermes_cli.main`);
`HERMES_DESKTOP_CWD` sets its working directory. `--gateway-url` with
`--gateway-ticket` (or `HERMES_DESKTOP_GATEWAY_URL` / `_TICKET`) skips attach once.

## Test hooks

| Flag | Effect |
|---|---|
| `--fixture state.json` | Start from a serialized `AppState` with no gateway (see `fixtures/`). A fixture's `now` freezes every relative time. |
| `--screenshot out.png` | With `--fixture`: render offscreen, write the PNG, exit. |
| `--size WxH`, `--scale F` | Logical window size and pixel scale. |
| `--screenshot-after-ms <ms> <path>` | Live window: capture the real surface after `ms`. |
| `--exit-after-ms <ms>` | Live window: close after `ms` (exit code 0). |
| `--dump-state <path>` | Mirror `{seq, frame, window, state, hit}` to `path` (written to `path.tmp`, then renamed) whenever it changes, at most every 50 ms. Also works with `--fixture --screenshot`. |
| `--control <path>` | Apply `Action`s appended to `path` as JSON lines (`{"action":"submit"}`), for driving the model without pointer input. |
| `--probe "text"` | No window: connect, send one prompt, print every action and command as JSON lines, exit when the turn completes. `--probe-answer once` answers an approval or clarify prompt; `--probe-timeout-ms` bounds the run. |

`hit` maps stable ids (`nav.<page>`, `sidebar.new_session`, `sidebar.session.<id>`,
`composer.input`, `composer.send`, `composer.stop`, `approval.<choice>`,
`clarify.choice.<index>`) to `[x, y, w, h]` in logical pixels. The facade reports no
widget rectangles, so they are computed from the layout's known geometry
(`hit_source: "estimated"`); an id is present only while its widget is drawn and enabled.
SIGTERM closes the window and exits 0. Escape does nothing.
