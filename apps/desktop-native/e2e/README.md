# Native desktop E2E

Tests for `hermes-desktop` (`apps/desktop-native`), the Rust UI built on `kernal_api::gfx`.
Everything here is stdlib Python: no venv, no npm, no browser.

## Strategy: a four-layer pyramid

| Layer | What it proves | Needs | Budget |
|---|---|---|---|
| 1. Model unit tests (`src/tests.rs`, in the crate) | every `AppState` transition, from recorded gateway event sequences | `soldr cargo test` | < 1 s |
| 2. Fixture snapshots (`snapshots.py`) | the view code paints each `fixtures/*.json` screen exactly as blessed | the binary; no display, no gateway | ~2 s |
| 3. Backend probe (`harness.py probe`) | the isolated gateway + mock model fixture works: prompt, approval, Stop, over the WebSocket protocol in pure Python | a Hermes interpreter | ~10 s idle host, ~25 s loaded |
| 4. Xvfb click-through (`clickthrough.py`) | the real window, real key and button events, real gateway: the wiring between layers 1-3 | `Xvfb` | < 60 s (about half is gateway boot) |

Put a new check on the lowest layer that can fail for the bug. A wrong transition is a
model test, a clipped label is a fixture, and only "the click did not reach the gateway"
belongs in the click-through.

The framework has no input-injection API and no accessibility tree, so layer 4 injects
through the X server (XTEST on a private `Xvfb`, `WAYLAND_DISPLAY` unset) and asserts on
the app's `--dump-state` file: the model as JSON plus the on-screen rectangle of every
clickable widget by stable id. Scenarios click `approval.once`, not pixel (812, 640).

## Running

```bash
cd apps/desktop-native/e2e
python3 run.py --fast     # snapshots + backend probe (default)
python3 run.py --all      # + Xvfb click-through
python3 snapshots.py [word ...]        # only fixtures whose name contains a word
python3 harness.py probe [--trace]     # backend only; --trace prints every gateway frame
python3 clickthrough.py [scenario ...] # boot hello approval stop switch clarify markdown nav
                                       # model_session model_default settings_config settings_key
                                       # capabilities cron profiles memory logs messaging
python3 clickthrough.py --list
```

Click-through scenarios run in groups (`clickthrough.GROUPS`: `chat`, `pages`, `gateway`).
Each group has its own Xvfb, backend and app window and the groups run side by side
(`--serial` runs them one after another); scenarios inside a group share the backend and
run in order. A scenario that restarts the gateway or cannot share a home goes in a group
of its own.

`run.py` builds the app once with `soldr cargo build` (`--no-build` skips it, `--profile
release` picks the optimized binary), runs the layers concurrently and prints a timing
table. Exit code 0 means every layer passed.

Environment:

| Variable | Meaning |
|---|---|
| `NATIVE_E2E_BIN` | a prebuilt `hermes-desktop` to test (skips the build) |
| `NATIVE_E2E_PYTHON` | interpreter for the gateway; default is the first that imports `aiohttp` + `websockets`: the running one, the local Hermes install's dependency environment, the checkout's `.venv` |
| `NATIVE_E2E_ARTIFACTS` | output directory; default `$TMPDIR/hermes-native-e2e-artifacts/<layer>/` |
| `TMPDIR` | where the temp homes go. The app shows the home's path (footer, Profiles, System), so for screenshots that will be published use a path without a username, e.g. `TMPDIR=$XDG_RUNTIME_DIR/e2e` |

## Checking migrated controls

Compare an Electron control with its native equivalent by following the click through
the view, action, response and visible state. Electron sources are available in Git
at `9c625010de^` under `apps/desktop/src`. Check empty lists, delayed replies, cancel,
reopen, keyboard focus, and whether the same control works after scrolling.

Use the offscreen click tests in `src/app.rs` for focus, filtering, disclosures,
clipboard contents and the last visible message. Use the live scenarios for settings,
credentials, platform search, Memory, agent details and toolset pagination. Assert
the effect of a click, including what must stay unchanged when the user cancels.
Inspect the rendered label as well as the hit rectangle. A blank button can pass
a coordinate-only test.

## Reblessing snapshots

```bash
python3 snapshots.py            # exit 1 lists what changed
xdg-open "$TMPDIR/hermes-native-e2e-artifacts/snapshots/index.html"   # golden | actual | diff
python3 snapshots.py --update   # copy the fresh renders over e2e/golden/
git add e2e/golden && git commit
```

Look at every changed image before `--update`: a golden is a claim that the screen is
right. A render that is byte-identical to its golden passes at once; otherwise up to 200
pixels may differ by more than 2 % per channel (`--max-diff`, `--fuzz`). A new fixture has
no golden and fails as `new` until blessed; a golden without a fixture fails until removed.

Renders are deterministic (the same binary gives byte-identical PNGs), so every change to
`src/view/`, `src/theme.rs` or a fixture changes goldens. Whoever makes that change
reblesses and commits `e2e/golden/` in the same commit.

## Writing a click-through scenario

A scenario is a function in `clickthrough.py` registered in `SCENARIOS`; its docstring is
the title in the report. Use `app.click("<hit id>")`, `app.submit(text)`,
`app.wait(what, predicate)` and assert on `app.dump()["state"]` (the `AppState` JSON, same
shape as the fixtures) or on `app.backend.mock.requests` (what the model was really asked).

- Wait for the effect of every click in the model before the next input. egui hit-tests
  once per frame at the latest pointer position, so a click followed at once by a pointer
  move can be attributed to the wrong widget; `app.click` paces itself, and a wait turns a
  swallowed click into a clear failure instead of a wrong-session prompt.
- Click by hit id (`sidebar.new_session`, `sidebar.session.<id>`, `nav.<page>`,
  `composer.input`, `composer.send`, `composer.stop`, `approval.<choice>`,
  `clarify.choice.<n>`), never by coordinates. A widget is in `dump["hit"]` only while it
  is on screen, so "Stop is gone" is `"composer.stop" not in dump["hit"]`.
- Every id is the rect the framework reported for its widget (`hit_source: "tracked"`);
  the app's README lists them. A control inside a scroll region has an id only while it
  is in the region's viewport, cut to the visible part. A long list is narrowed by typing in the filter
  (`pick_model`), not by scrolling. `hit_ending(app, prefix, suffix)` finds an id whose
  middle is data.
- `app.backend.rest("GET", "/api/config")` asks the gateway directly (a fresh
  `native-http` ticket per call), to prove a change landed in the backend and not only in
  the app's model. Secrets: assert the typed value is in the profile's `.env` and absent
  from `app.dump_path`.
- The gateway answers `/api/model/*` with 503 "Restart required" once the checkout's HEAD
  differs from the commit it started at. Every run starts its own gateway, so do not commit
  or switch branches while a run is in flight.
- `app.click` waits until two dumps a frame apart agree on the widget's rect: a widget can
  be in the dump at one place and move in the next frame while the layout around it is
  still changing. It then reads the press receipt (`dump["press"]`: `count`, `frame`, `x`,
  `y` and the `widgets` under the pointer in the frame that was on screen): a press that
  landed on no widget is repeated at the widget's new place (`app.clicks_retried` counts
  them), one that landed on another widget fails the scenario.
- A change the app shows before the gateway answers (Pause, Resume, a skill toggle) is
  settled only when its in-flight marker is gone, so wait on that marker, read as the model
  writes it (`pages.cron.pending` is a list of `{id, before}` rows, `busy` a list of ids),
  before asking the gateway over REST. `python3 stress.py --clicks 100` repeats Pause /
  Resume and counts clicks that missed and answers the model reported too early.
- Page scenarios live in `pages.py`. Seed state through Hermes's own stores with
  `app.backend.python_snippet(code)` (a pairing request, memory entries), not by writing
  their files. After a gateway restart call `app.backend.refresh()` before the next
  `rest()`.
- Screenshots are evidence for people, not assertions.

## Files

| File | Job |
|---|---|
| `mock_llm.py` | OpenAI-compatible mock model. `--port 0` prints `{"port", "url"}`. Reply chosen by a marker in the last user message |
| `harness.py` | `with backend() as b:` temp home + mock + isolated gateway, always torn down; `GatewayClient` (JSON-RPC over a stdlib WebSocket); `probe` |
| `x11.py` | private `Xvfb`, raw X11 client: XTEST input, window lookup, screenshots, pixel helpers |
| `snapshots.py` | layer 2 |
| `driver.py` | `App`: the process, its window, the state dump, clicks and typing |
| `clickthrough.py` | layer 4: chat, model and settings scenarios, the groups and the runner |
| `pages.py` | layer 4: capabilities, cron, profiles, memory, logs, messaging |
| `stress.py` | Pause / Resume in a loop: missed clicks and early "settled" reports |
| `run.py` | entry point and timing table |
| `golden/` | blessed fixture renders, one per `fixtures/*.json` |
| `evidence/` | screenshots linked from the migration state log |

### Mock model markers

| Marker in the prompt | Reply |
|---|---|
| (none) | `Hello from the mock inference server! The full boot chain is working.` |
| `E2E_APPROVAL_COMMAND_TRIGGER` | a `terminal` tool call `rm -rf /tmp/hermes-e2e-approval-probe`, so the gateway raises an approval; after the tool result: `Approved command finished. The approval flow is working.` |
| `E2E_BLOCKING_CLARIFY_TRIGGER` | a `clarify` tool call (`Should the mock keep working?`, Yes / No) |
| `E2E_PROVIDER_FAILURE_TRIGGER` | HTTP 401 `invalid_api_key` |
| `E2E_SLOW_STREAM_TRIGGER` | 60 words, one per 0.25 s: time to click Stop |
| `E2E_MARKDOWN_TRIGGER` | headings, lists, inline code, a fenced code block, a quote |

`GET /__mock/requests` (or `backend.mock.requests` in process) lists every completion the
gateway asked for, including `aborted: true` when it hung up mid-stream.

## Isolation

The backend never touches the developer's Hermes. Each `backend()` creates a private
`HERMES_HOME` and `HOME`, starts the gateway with a scrubbed environment (`env -i`
equivalent) and hands the app a wrapper script for `HERMES_DESKTOP_HERMES` that does the
same. Teardown signals every process whose environment names that temp home, then deletes
it; this also runs on failure, timeout, SIGINT and SIGTERM. Instances share nothing, so
layers and whole runs can overlap.

## Gateway protocol notes (verified against the live gateway)

- Events: `{"method": "event", "params": {"type", "session_id", "payload", "execution_generation", "seq"}}`; the first frame is `gateway.ready`.
- `runtime.describe` lists `session_create.sources` (`gui`, `tui`, `cli`, ...). Then `client.capabilities {server_requests: true}`, `session.create {request_id, source}`, `prompt.submit {session_id, text, input_id}`.
- A turn streams `message.start`, `message.delta {text}`, `message.complete {text, outcome, status}`.
- An approval is the event `approval.request {prompt_id, execution_generation, command, choices}` answered by the RPC `approval.respond {session_id, prompt_id, choice, execution_generation}`.
- Stop is `session.interrupt {session_id, execution_generation}`; the turn ends with `outcome: "cancelled"`, `status: "interrupted"`.
