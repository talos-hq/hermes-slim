# hermes-desktop (native)

A native desktop UI for Hermes, written in Rust on the `kernal-api` gfx facade. It talks
to the same local gateway as the Electron app (`hermes gateway attach`, protocol
`hermes-gateway-v1`) and never imports `egui`, `winit` or `tokio` directly.

`kernal-api` is pinned to a git revision (forge-ci/kernal-api#782) for the chat widgets
(markdown, stick-to-bottom scrolling, the cross-thread repaint handle, clipboard copy)
and the shell layout: panes, fill scroll regions, `scroll_rows`, regions, button kinds,
sized labels, explicit focus and `Frame::tracked` widget rectangles.

The window is three panes (`view/shell.rs`): a resizable sidebar (237 to 360 px) with its
own fill and scroll, a status footer as tall as its row, and the page in what is left.
A page draws its top bar, any bottom strip (`PaneOptions::fit`: the composer, an open
detail card) and then one `ScrollOptions::fill` region. Nothing measures heights by hand.

## Architecture

```
src/model/         AppState, Action, Command and update(): pure, serde, no I/O;
                  pages/ holds one state+update file per page
src/gateway/rest.rs  REST helper (ticket per request) for page fetches
src/gateway/      attach.rs (runs `hermes gateway attach --json`), protocol.rs (wire
                  shapes), client.rs (the socket actor on the "hermes-gateway" thread)
src/view/         shell, sidebar, nav, chat, transcript, composer, prompts, boot and
                  pages/ (a PAGES table: one row per page, stubs for the unbuilt ones)
src/app.rs        gfx::App glue: drain worker actions, render, apply UI actions, hooks
src/theme.rs      Classic palette (dark/light), card and bubble fills, 13 px text
src/probe.rs      --probe: the same worker and model with no window
src/tests.rs      model tests driven by recorded gateway turns in testdata/
```

Data flows one way. The view reads `AppState` and emits `Action`s; `update` applies an
action and returns `Command`s; the worker turns commands into RPCs and gateway frames
back into actions. The UI thread and the worker share nothing but two channels.

## Adding a page

A page is two files and two table rows; nothing else is shared between pages.

1. `src/model/pages/<page>.rs`: `pub struct State` (serde, `Default`) and
   `pub fn update(&mut State, PageEvent, &PageEnv) -> Out`. Register it in the `pages!`
   table in `src/model/pages/mod.rs` (`Variant => module`); state then lives at
   `AppState.pages.<page>` and in fixtures under `"pages": {"<page>": ...}`.
2. `src/view/pages/<page>.rs`: `pub fn render(&mut Frame, &AppState, &mut ViewCtx)`,
   listed in `PAGES` in `src/view/pages/mod.rs`. Wrap the body in `page_frame`.

`update` receives `PageEvent::Opened` (page shown, or gateway reconnected while shown),
`PageEvent::Ui { name, value }` (sent by the view with `ctx.page_ui(page, name, value)`)
and `PageEvent::Fetched { tag, result }`. To load or save, push a fetch into `Out`:
`out.get(PAGE, "tag", "/api/...")`, `out.http(PAGE, "tag", HttpMethod::Put, path, body)`
or `out.rpc(PAGE, "tag", "method", params)`; the answer returns to the same page under
the same tag. Keep what you fetch in a `Remote<T>` (`Idle`/`Loading`/`Ready`/`Failed`)
and settle it with `Remote::settle(result, parse)`. `Out` can also set a notice or
navigate. REST calls go through `gateway/rest.rs`: a fresh `native-http` ticket per
request in `X-Hermes-Gateway-Ticket`, no `Origin`. `models.rs` is the worked example;
drive a page from a test or `--control` with
`{"action":"page","page":"models","event":"ui","name":"refresh"}`.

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
| `--dump-state <path>` | Mirror `{seq, frame, window, state, hit, press}` to `path` (written to `path.tmp`, then renamed) whenever it changes, at most every 50 ms. `press` is the last primary-button press: its `count`, `frame`, position and the `hit` ids under it in the frame that was on screen. Live dumps withhold changed targets on the first frame of a layout transition, then track motion during scrolling. Also works with `--fixture --screenshot`. |
| `--control <path>` | Apply `Action`s appended to `path` as JSON lines (`{"action":"submit"}`), for driving the model without pointer input. |
| `--probe "text"` | No window: connect, send one prompt, print every action and command as JSON lines, exit when the turn completes. `--probe-answer once` answers an approval or clarify prompt; `--probe-timeout-ms` bounds the run. |

`hit` maps stable ids to `[x, y, w, h]` in logical pixels. Every rect is the one
`Frame::tracked` reported for the widget in that frame (`hit_source: "tracked"`): draw a
clickable widget through `ViewCtx::track(f, id, |f| ...)` (`track_if` when it is only
sometimes clickable) and it is in the map. An id is present only while its widget is
drawn and enabled, and a rect inside a scroll region is cut to the region's viewport
(`ViewCtx::scroll`, `ViewCtx::scroll_rows`, `kit::Lay::commit_in`), so a widget scrolled
out of view has no id.

Ids: `nav.<page>`, `sidebar.new_session`, `sidebar.search`, `sidebar.session.<id>`,
`session.rename`, `session.delete`, `composer.input`, `composer.send`, `composer.stop`,
`approval.<choice>`, `clarify.choice.<index>`, `clarify.input`, `footer.model`,
`<page>.notice.dismiss`; Models: `models.filter`, `models.refresh`,
`models.row.<provider>.<model>`, `models.apply.session|default`, `models.confirm`;
Settings: `settings.save`, `settings.revert`, `settings.theme.dark|light`,
`settings.toggle.<key>`, `settings.field.<key>`, `settings.option.<key>.<option>`,
`settings.key.filter`, `settings.key.open|remove.<KEY>`, `settings.key.input`,
`settings.key.save|cancel`; the other pages use `<page>.action.<name>`,
`<page>.row.<id>` and `<page>.form.<field>`.

Pages can also be driven without pointer input through `--control` page events, asserting
on `state.pages.<page>`, for example
`{"action":"page","page":"models","event":"ui","name":"select","value":{"provider":"custom","model":"m"}}`
then `..."name":"apply","value":"session"` (or `"default"`); for Settings
`"name":"edit","value":{"key":"approvals.mode","value":"smart"}` then `"name":"save"`,
and `"name":"set_key"` / `"remove_key"` with `{"key":"OPENROUTER_API_KEY","value":"..."}`.
SIGTERM closes the window and exits 0. Escape does nothing.

### Live graphics benchmark

Linux windows use hardware OpenGL through the optional kernal-api EGL backend.
The desktop enables it by default. Set `LIBGL_ALWAYS_SOFTWARE=1` to compare
the CPU path on the same build. Offscreen PNGs always use the CPU renderer.

From this directory on a live X11 or XWayland display, run

```sh
soldr cargo build --profile dev --features frame-bench
soldr cargo build --release --features frame-bench
python3 e2e/bench.py
```

The driver opens temporary fixture windows, with five warmup frames and 100
measured frames per workload (10 for idle). It times 1280×800 at 1× and
1920×1200 at 1.5×. Resize varies the logical dimensions from 1024×700 to
1600×960. Latencies in milliseconds include a server round trip and, on OpenGL, a GPU
completion fence. FPS and process CPU percent include pacing for idle (2 Hz)
and streaming (one token per frame, up to 60 Hz). The scroll and resize tests
are uncapped. FPS measures completed work, independent of monitor refresh.
Phase means split layout, tessellation and draw submission, and presentation.
The middle phase also includes resize setup. Debug denotes the dev profile.

For a separate correctness run, set `KERNAL_VERIFY_DAMAGE=1` when running
`python3 e2e/bench.py release`. Each partial GPU redraw is read back and
compared byte for byte against a complete GPU redraw of the same frame.
Check stderr for `verified partial redraw` to confirm coverage. Readback
and the second render distort timings, so unset the variable for benchmarks.

The benchmark also writes per-phase percentiles to stderr. Each
`phase_ms` row contains the case, HiDPI flag and percentile followed by
these values in milliseconds, in order.

| Field | Interval |
|---|---|
| configure | Window configuration and initial X sync, when applicable |
| layout | egui input handling, widget layout and interaction |
| tessellation | Shape selection, clipping and tessellation |
| submission | CPU time submitting GL paint commands, texture updates and any retained-buffer blit |
| GPU | GL_TIME_ELAPSED query for the submitted paint commands, overlapping CPU time |
| swap | EGL presentation call |
| finish | CPU wait for glFinish |
| sync | Final X server round trip |
| residual | Other host work including resize storage, damage calculation and partial clear |
| total | Completed wall-clock frame time |

The GPU query runs only on painted GL frames and returns zero on skipped
draws. Each percentile is computed separately for its column. Do not sum
percentiles. Run the same matrix repeatedly to assess scheduling variance.
Use the first OpenGL results from issue #348 for OpenGL comparisons.

For CPU measurements, run `LIBGL_ALWAYS_SOFTWARE=1 python3 e2e/bench.py release`.
Compare the same scale and workload against the #352 release medians and
a fresh run of that revision. CPU usage sums all worker threads.

The software renderer compares shapes before tessellation and restores
unchanged background layers for partial draws. On local X11 with MIT-SHM
1.2 it paints directly into shared memory. Other X11 connections receive
cropped uploads. The paint mean includes rasterization and any wait for
the previous shared buffer. Presentation includes the final X sync.
Run the CPU benchmark separately with `KERNAL_VERIFY_DAMAGE=1` to check
each partial or unchanged frame against a full render. Verification adds
a second paint and must be disabled for timing.
