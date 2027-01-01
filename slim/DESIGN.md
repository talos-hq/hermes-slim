# hermes-slim design

## Goal
A consulting-grade, fast, antivirus-friendly install of NousResearch Hermes Agent
that is pre-wired to OpenRouter + `deepseek/deepseek-v4.1-flash`, hides Nous
Portal/login/model surfaces, and brings the gateway up as part of startup.
Telegram bot provisioning comes in a later phase.

## Repos (org: github.com/hermes-slim)
- `talos-hq/hermes-slim` — fork of `NousResearch/hermes-agent`.
  - `upstream` branch: old mirror of `NousResearch/hermes-agent@main`, no longer
    updated (the sync job compares against `NousResearch:main` directly). Never edited.
  - `main` branch: `upstream` + our patches. All our code lives under `slim/`
    and `.github/workflows/slim-*.yml`; upstream files are touched only by small,
    clearly marked hooks to keep merges trivial.
- `hermes-slim/wheels` — wheels we build ourselves for packages lacking a usable
  wheel on one of our targets (e.g. `cryptography` on macOS x64). Published as
  GitHub Release assets; consumed via `--find-links`.

## Targets
| id            | runner            | python                      |
|---------------|-------------------|-----------------------------|
| win32-x64      | windows-latest              | python.org NuGet `python` 3.14.9 (PSF-signed) |
| win32-arm64    | windows-11-arm              | python.org NuGet `pythonarm64` 3.14.9 (PSF-signed); install.ps1 picks it on ARM64 and falls back to x64 (emulated) for releases without it (#143) |
| darwin-x64     | macos-15-intel              | python-build-standalone 3.14.9 |
| darwin-arm64   | macos-latest                | python-build-standalone 3.14.9 |
| linux-x64-musl | ubuntu-latest + alpine:3.22 | python-build-standalone 3.14.9 (musl) |

Python and uv downloads reuse upstream's sha256 pins in `pm/lock.json`.

## Install strategy: blessed bundle ("artifact cache")
Instead of running Hermes' installer (downloads uv, Python, runs pm, fetches
dozens of packages at install time — what AV products flag), CI produces one
self-contained archive per target:

```
hermes-slim-<ver>-<target>.tar.zst   (Windows also ships a transitional .zip, #141)
  python/          relocatable CPython 3.14 (python-build-standalone)
  app/             hermes source at the tagged commit
  site-packages    every dependency pre-installed from uv.lock (+ our wheels)
  pm-store/        node, npm, ripgrep (+ git on Windows), staged by PM itself (#142)
  bin/hermes(.cmd) launcher
  bin/hermes-slim-setup(.cmd)
  SHA256SUMS
```
Client install = download → verify sha256 → unpack → run setup. No network
package resolution, no compilers, no `curl | sh`.

How a bundle is built (`slim/build_bundle.py`; natively, or on Linux for any target as below):
1. Unpack the pinned CPython.
2. `uv export --frozen` the lock for core + extras `telegram mcp ddgs sms`
   (`sms` = aiohttp, which the gateway's `/health` API server needs).
3. `uv pip install --no-deps --no-build --find-links <hermes-slim/wheels>`.
   `--no-build` is deliberate: if any package lacks a wheel for a target the
   build fails, and the fix is a wheel in hermes-slim/wheels, never a compile
   on the client.
4. Copy the Hermes source (including `apps/desktop`, `apps/shared`, `web`, `ui-tui`,
   and `assets`, minus website and tests) to `app/`, add launchers that set
   `PYTHONPATH=app`, `HERMES_SLIM=1`, and the bundle's `HERMES_DESKTOP_*` runtime paths.
5. Prebuild the tools Hermes' PM would otherwise download on first use
   (`slim/pm_tools.py`): `pm.prepare_tools` installs `node`, `npm` and `ripgrep`
   (plus `git`, i.e. PortableGit, on Windows) for the target into `pm-store/`, keeps
   only those entries, and the install stamp's `bundledStore` names the store.
   `pm.paths.bundled_store_root` adds it as a read-only root to every PM lookup, so
   `pm.ensure`/`installed_package` resolve there and the client downloads nothing.
   Installs PM still makes (chromium, ffmpeg) go to the writable store, as before.
   - **POSIX git** stays the system's: PM's `Git` package is Windows-only by design.
   - **Chromium and ffmpeg** stay on demand: 100+ MB each, for features most installs never use.
   - **Native builds only:** npm's install step runs the target's `node`; a cross build
     ships no `pm-store` and says so. Every CI leg builds natively.
   - **Signing:** `pm-store` binaries are signed with the rest (vendor Developer ID
     signatures such as Node's are kept: they carry the `allow-jit` entitlement V8
     needs); `pm_tools.py reseal` then re-records PM's digests over the signed bytes.
   - **Size:** linux-x64 118 → 173 MiB (`node` is a 150 MB binary).

### Cross builds (#128)
A linux-x64 host builds every target: `build_bundle.py --target win32-x64` on Linux.
Nothing in a bundle is compiled for the build host, so the only steps that need
the target are the ones that run its interpreter. The cross build stages the
host's own bundle first (`WORK/host`, shared between targets with `--host-work`)
and uses it in their place:
- **Dependencies:** `uv pip install --target <site-packages> --python-platform
  <triple>` (`slim/cross.py` `UV_PLATFORM`). The build evaluates the exported
  markers itself against the target's marker environment and gives uv a
  marker-free list: uv calls the Windows machine `x86_64`, CPython says `AMD64`,
  and uv alone silently dropped `nemo-relay` and `ruamel-yaml-clib` there.
- **Bytecode:** the host's warm-up module list plus `slim/warm/<target>.txt`
  (modules that target's first launch imports beyond Linux; ~300 on Windows,
  ~10 on macOS), compiled by the host's CPython 3.14.9. Bytecode is the same on
  every platform. Regenerate a list from native bundles with
  `python slim/cross.py warm-extras`.
- **Differences from a native build:** no console-script wrappers in
  `python/bin` / `python/Scripts` (the launchers never use them), and Windows
  text files keep the repository's LF line endings.

### Why macOS x64 broke upstream
`cryptography==50.0.2` (a core dependency) ships no macOS x86_64 wheel, so
Intel Macs compile it from source, which needs Rust and OpenSSL headers.
hermes-slim/wheels builds it once in CI against a static OpenSSL 3.5 LTS with
`MACOSX_DEPLOYMENT_TARGET=11.0`. Everything else in our closure has cp314
wheels for all four targets. That OpenSSL is configured with `no-module`, so its
legacy provider is linked in; as a loadable module it would be searched for in the
CI runner's build prefix and every import would warn (#367).

### macOS without developer tools
A customer's Mac has no Xcode or Command Line Tools, and `/usr/bin/{git,python3,xcrun,...}`
are then stubs whose launch opens Apple's install dialog. Nothing Hermes runs by
itself may launch one (#367):
- The desktop build's two Objective-C helpers ship compiled in
  `app/apps/desktop/electron/native/prebuilt/` (`stage_desktop_helpers`); the build
  on the Mac copies them instead of calling `xcrun clang`.
- git and python3 lookups go through `hermes_platform/resolver/git.py`, which
  treats a stub without developer tools behind it as missing.
- `slim/macos/clean_mac_smoke.sh` hides the developer tools on CI's Intel Mac,
  installs, starts the login service, and builds, opens and reopens Desktop while
  tracing every exec. It fails if any stub is launched.

### Oldest macOS
| Part | Needs | Set by |
|---|---|---|
| `hermes`, gateway, setup | macOS 11 | cryptography wheel, unpacker |
| Desktop build, dashboard, TUI | macOS 13.5 | PM's Node 26 |
| Packaged Desktop app | macOS 13.0 | Electron 44 |

`install.sh` and the `.pkg` refuse older Macs before replacing an install, and
`install.sh` and `hermes desktop` say so between 11 and 13.5. `slim/macos_floor.py`
reads every shipped Mach-O and fails the bundle build if a pin raises these.

## Setup flow (`slim/setup` — `hermes-slim-setup`)
Interactive TUI by default; every field has a CLI flag/env var so CI runs fully
non-interactive (`--non-interactive` fails instead of prompting).

Fields (phase 1):
- first name, last name — trimmed, internal whitespace collapsed, validated
  (letters/digits/-/' only, 1–40 chars). Stored for later bot naming.
- OpenRouter API key — format check (`sk-or-`), optional live check
  (`GET /api/v1/key`), skippable with `--skip-online-checks`.
- model — fixed default `deepseek/deepseek-v4.1-flash`, overridable by flag.

Writes exactly what Hermes' OpenRouter wizard flow writes, through Hermes' own
`save_env_value` / `save_config`:
- `.env`: `OPENROUTER_API_KEY`, plus `API_SERVER_KEY` (random), `API_SERVER_HOST=127.0.0.1`,
  `API_SERVER_PORT` (default 8642) so the gateway serves `/health`.
- `config.yaml`: `model.{default,provider: openrouter,base_url,api_mode: chat_completions}`,
  `nous.guest: false`, `slim.{first_name,last_name}`.
Having a provider configured satisfies Hermes' first-run guard, so no wizard appears.

Then the gateway: `hermes gateway install --force --start-now --start-on-login`
(launchd `ai.hermes.gateway` / systemd user unit / Windows scheduled task) with
`HERMES_NONINTERACTIVE=1` when run with `--service` (the installers pass it), otherwise a detached
`hermes gateway run`. Setup succeeds only once `GET http://127.0.0.1:8642/health`
returns `{"status":"ok"}`. The gateway runs with zero messaging platforms until Telegram
is added.

Phase 2 (deferred): Telegram — user id, 4 bots, usernames
`hermes_<first>_<last>_<N>_bot` (N=1..4), tokens validated with `getMe`.

## Nous surfaces
Hidden, not deleted, when `HERMES_SLIM=1` (set by the launchers). Two upstream
touch points, 5 lines total:
- `plugins/model-providers/nous/__init__.py`: `hidden=True`, which drops Nous from every
  provider picker (CLI, TUI, Telegram `/model`, dashboard) via `listed_canonical_providers()`.
- `hermes_cli/setup.py`: the "Quick Setup (Nous Portal)" first-run choice is removed.
`nous.guest: false` in config disables the Nous free-tier fallback.

## Upstream sync
`slim-upstream-sync.yml` (scheduled + manual), using only `GITHUB_TOKEN`
(`contents: read`, `issues: write`), reports how many commits `nous/main` is
ahead of `main` and which files a merge would conflict on, with a link to the
run. It edits one comment in place on the open issue titled "Upstream sync
status" (created if missing) rather than posting daily; org policy forbids
Actions from opening PRs. The sync lands through a branch here that merges
`nous/main`, resolves conflicts and is opened from a person's account (the
bundle matrix runs on that PR); merge with a merge commit. The `upstream` branch is no longer
updated.
Upstream's own workflows are disabled in this fork via the Actions API
(`gh workflow disable`), which survives merges without editing their files.

## Install entry points
- macOS / Linux: `curl -fsSL https://raw.githubusercontent.com/talos-hq/hermes-slim/main/slim/install.sh | sh`
  (or download and run it) — picks the target, verifies sha256, unpacks to `~/.hermes-slim/current`,
  links `hermes` into `~/.local/bin`, runs setup with `--service`.
- Windows: `slim/install.ps1` — same, into `%LOCALAPPDATA%\\hermes-slim`, adds `bin` to the user PATH.

Both fetch the bundle over 8 parallel HTTP byte ranges (`--jobs` / `-Jobs`) into
`<dir>/downloads`. Both resolve the release from `hermes-slim-manifest.txt` (`release TAG`, then
`KIND TARGET NAME SHA256 SIZE` per asset; written by `slim/release_manifest.py` in the release
job), which the release CDN serves without api.github.com's 60-calls-per-hour-per-IP limit; a
release without one falls back to a single API call, and a 403 there is reported as a rate
limit (#146). Every download then pins to the manifest's tag. On a
host without zstd it starts the standalone decompressor (and its checksum) in the background
before the bundle, so nothing independent queues behind the bundle (#144). Every stage resumes: a range continues from its last byte after a
dropped connection or a killed run, and a rerun skips a download or unpack already finished
for the same sha256 (`.bundle-sha256` in the unpacked tree marks it complete).

A bad connection is the case both installers are built for. Every transfer abandons a link
that is silent for 20 s (curl's `--speed-limit 1024 --speed-time 20`; a per-read deadline in
install.ps1), since a dead Wi-Fi link or a wedged proxy holds the socket open forever and
resuming loses nothing. A range attempt joins its part only when the server answered 206 with
a `Content-Range` starting at exactly the byte asked for, so an error page, a stale range or
a proxy's whole-file 200 never lands in the file; a whole-file 200 switches to one resumable
stream. Rounds that gain bytes retry at once, rounds that gain none back off (1, 2, 4, 8, 16,
then 30 s), and about two minutes without a byte stops with "rerun to resume". Small files
(manifest, checksum, helper) retry the same way, and only a 404/410 means "absent": a mirror
may publish no checksum, but a checksum it failed to serve stops the install rather than
installing unverified.

Unpacking is the installers' other long pole: ~27,000 files, and on Windows Defender scans
each one as its handle closes, so `zstd | tar` (one stream decoded in order, one file closed
at a time) waits on every scan in series. Bundles are therefore written in zstd's seekable
format (`slim/zstd_frames.py`): independent 8 MiB frames, each with a content checksum, then
a seek table in a skippable frame. That costs ~1% in size, and any zstd decoder still reads
it as one stream. `hermes-slim-unpack` (`slim/unpack`, Rust, built with soldr) reads the
table and decodes frames on every core, parses the tar on one thread, and creates, writes,
timestamps and closes files on a pool of writers so the per-file scans overlap. Links are
made only after every file is written (no write can follow one out of the install), `..`
and absolute paths are refused, and modes and PAX mtimes are kept to the nanosecond (Python
checks a `.pyc` against its source's mtime; tarfile's rounded header value is a second
off). The release ships it for macOS, Windows (native on ARM64, signed with the bundle) and Linux
(static musl binaries: linux-x64 serves the glibc and Alpine bundles alike) as
`unpack TARGET NAME SHA256 SIZE` in the manifest. The installers fetch it alongside the
bundle, pinned to that sha256, in place of the zstd helper; a mirror or a local archive may
have it beside the bundle. A checksum mismatch stops the install; a missing unpacker, or one
that fails to unpack, falls back to `zstd | tar`. The bundle job prints both timings on each
runner (`slim/bench_unpack.py`).

A release install does not wait for the download to finish before unpacking. Beside each
bundle the release publishes `ARCHIVE.frames` (`slim/zstd_frames.py`): the archive's size and
sha256, then every frame's compressed size, decompressed size and sha256, and the seek
table's; the manifest pins it as `frames TARGET NAME SHA256 SIZE`. With the unpacker and a
pinned index the installers hand the URL to `hermes-slim-unpack --url`, which fetches frames
in archive order over several connections (one range request per ~2 MiB frame, so they land
roughly in the order tar needs them), checks each frame's sha256 once all its bytes are in,
decodes it only if it matches, and feeds the tar parser and the writer pool while later
frames are still downloading: download, decompression and file writes overlap. A dropped or
stalled transfer resumes from the last byte received (30 s per request, give up after two
minutes without a byte, like the installers' own downloads), a frame that does not match is
fetched again, and the whole archive's sha256 is checked at the end. Nothing unverified is
decoded or written, and the tree goes into `hermes-slim.new`, which only a successful run
moves into place. HTTPS uses the OS's own certificate store and honours `HTTPS_PROXY`. Any
failure (no index, a server that ignores ranges, a network that will not recover) falls back
to downloading the bundle first, then unpacking it. Windows
unpacks the `.tar.zst` with the release's `zstd-win32-x64.exe` (facebook/zstd's win64 build,
pinned in `slim/zstd_windows.py` and Authenticode-signed with the bundle) piped through
`cmd` into System32's `tar.exe` (#141); a release with only a `.zip` still extracts with
`ZipFile`, never `Expand-Archive` plus a per-file `Unblock-File` walk (201s → 7s for v0.1.0). Tests: `slim/tests/test_install_download.py`
(install.sh) and `slim/tests/install_ps1_test.ps1` (install.ps1), both against
`slim/tests/range_server.py`, which breaks the connection the ways a bad network does: drops
each range mid-transfer, stalls it on a silent socket, goes down for seconds, answers a small
file with a 503, or ignores ranges like some proxies. The audit's Windows legs run the
install.ps1 driver under Windows PowerShell 5.1.

## Signed binaries (Windows Smart App Control)
Smart App Control, on by default on fresh Windows 11 installs, refuses to run or load
any unsigned binary, and has no per-app exception: the only way past it is turning it
off for good. So the Windows bundle ships signed binaries only:
- The interpreter is python.org's CPython (the NuGet `python` package, same version as
  the other targets), which the Python Software Foundation signs. python-build-standalone's
  Windows build, which upstream Hermes (via uv) and earlier bundles used, is unsigned:
  that is what SAC blocked.
- Dependency wheels ship ~110 unsigned `.pyd`/`.dll` (pywin32, Pillow, lxml, cryptography,
  pydantic-core, aiohttp, ...). `build_bundle.py --stage-only` lists them in
  `unsigned.txt` (`slim/pe_signatures.py`); CI signs that list with our Azure Artifact
  Signing certificate profile, checks every `.exe/.dll/.pyd` with `Get-AuthenticodeSignature`,
  then `--package-only` zips it. A `v*` tag fails if anything is not validly signed.
- Repo secrets: `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`,
  `AZURE_SIGNING_ENDPOINT`, `AZURE_SIGNING_ACCOUNT`, `AZURE_SIGNING_PROFILE`.

## Known gaps
- `HERMES_SLIM=1` is also written to `~/.hermes/.env`, which Hermes loads before provider plugins, so
  service-started gateways hide Nous too.
