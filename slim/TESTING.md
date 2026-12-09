# hermes-slim testing plan

## Layers

| Layer | What | Where | Runs |
|---|---|---|---|
| 1. Unit | name trim/validation, bot username format + 32-char limit, OpenRouter key format, default model, non-interactive missing-value failure | `slim/tests/test_setup.py` (stdlib unittest) | every push/PR, `unit` job |
| 2. Wheel | cryptography macOS x64 wheel: links no non-system OpenSSL (`delocate-listdeps`), imports, Fernet round-trip | hermes-slim/wheels `build.yml` | wheels repo push |
| 3. Bundle build | every dependency installs from wheels with `--no-build` on the target itself | `slim/build_bundle.py` | `slim-bundle` matrix |
| 4. Client smoke | unpack the archive into a fresh dir with a throwaway `HERMES_HOME`, then run the steps below | `slim/smoke_test.py` | `slim-bundle` matrix |
| 5. Live model | `hermes -z "Reply with exactly: PONG"` through OpenRouter → DeepSeek | `slim/smoke_test.py`, only when the `OPENROUTER_API_KEY` repo secret is set | `slim-bundle` matrix |

Smoke steps (layer 4):
1. The bundled interpreter imports every compiled dependency (cryptography's Rust bindings,
   pydantic-core, jiter, Pillow, pillow-heif, psutil, aiohttp, httptools, watchfiles, ...).
2. `hermes --version` runs.
3. Setup rejects bad input non-interactively (blank first name → exit 2).
4. `hermes-slim-setup --non-interactive` with untrimmed names (`"  Ada "`, `" Love lace"`) →
   stored as `Ada` / `Lovelace`.
5. The gateway starts and `GET 127.0.0.1:8642/health` returns `{"status":"ok"}`.
6. `config.yaml` has `provider: openrouter`, `deepseek/deepseek-v4.1-flash` and the OpenRouter
   base URL; `.env` has `OPENROUTER_API_KEY`.
7. `hermes gateway stop` stops it.

## Target matrix

| Target | Runner | Notes |
|---|---|---|
| win32-x64 | `windows-latest` | `.tar.zst` via `zstd-win32-x64.exe` + `tar.exe` (plus a transitional `.zip`), `.cmd` launchers |
| win32-arm64 | `windows-11-arm` | native ARM64 CPython; unpacks with the x64 `zstd-win32-x64.exe` (no ARM64 build upstream; runs emulated) |
| darwin-x64 | `macos-15-intel` | the case that broke upstream; uses the hermes-slim/wheels cryptography wheel |
| darwin-arm64 | `macos-latest` | |
| linux-x64-musl | `ubuntu-latest` in `alpine:3.22` | musl Python from python-build-standalone |

## Running locally

```sh
python3 -m unittest discover -s slim/tests
# musl, in Docker:
docker run --rm -v "$PWD":/src:ro -v hs-work:/work alpine:3.22 sh -c '
  apk add -q python3 git && git config --global --add safe.directory /src &&
  python3 /src/slim/build_bundle.py --work /work --out /work/dist &&
  python3 /src/slim/smoke_test.py /work/dist/*.tar.zst'
```

## Windows 7 guest acceptance

Provision a dedicated Linux x64 runner with KVM, QEMU, xorriso, Python 3.11 or
newer, clang, llvm-dlltool, and lld-link. Restrict its runner group to
`talos-hq/hermes-slim/.github/workflows/slim-win7-guest.yml@refs/heads/main`
before enrollment. Set `WIN7_GUEST_RUNNER_GROUP` and `WIN7_GUEST_RUNNER_LABEL`
to the dedicated `hermes-win7` group and label.

Set `WIN7_GUEST_IMAGE` to the approved standalone qcow2 path and
`WIN7_GUEST_IMAGE_SHA256` to its digest. The image must boot with BIOS and IDE
and provide Windows 7 SP1 x64, 64-bit PowerShell 5.1, a QEMU guest agent on
the standard virtio port, and the signing roots and antivirus configuration
required for the offline test. The host boots a disposable disk overlay.

Dispatch **Slim Windows 7 guest acceptance** on main. Run `loader-fixture`
to collect the expected missing-entry-point status. Run `candidate` with
the successful signing run ID to exercise the signed installer and CLI.
Both modes retain the guest logs and hash-bound receipt.

For a stable release, push the release tag at the default branch's current
commit, then dispatch the signed candidate build and the guest run before
advancing that branch. The release job requires a passing receipt for the
tagged commit and the exact signed installer and ZIP. If the release job ran
before the guest finished, rerun the failed release job after it passes.
Restrict creation of stable release tags to the current gated default-branch
commit and protect those tags from modification or deletion.

### Windows 7 feature boundary

The Windows 7 SP1 x64 candidate ships a patched CPython 3.14.9 runtime (`slim/build_win7_python.py`)
plus all nine bundled Rust PyO3 native wheels compiled against `x86_64-win7-windows-msvc`
(`slim/build_win7_wheels.py`: `pydantic-core`, `jiter`, `rpds-py`, `watchfiles`, `resvg-py`,
`primp`, `nemo-relay`, `cryptography`, `firecrawl-anydoc`). CI enforces zero Windows 8+/10+ hard-imports across the
Python runtime and all nine wheels (`slim/win7_import_audit.py --allowlist slim/win7_audit_allowlist.json --fail`).

Bundled external helper tools with no upstream Windows 7 build remain allowlisted and fall back
gracefully or are unsupported on Windows 7 SP1:

| Bundled component | Win8+/10+ API blocker | Windows 7 SP1 boundary / fallback |
|---|---|---|
| `pm-store/git-*/usr/bin/msys-2.0.dll` | `GetSystemTimePreciseAsFileTime`, `CreateFile2`, `SetThreadDescription` | Git for Windows / MSYS2 requires Win8+; Hermes falls back to system `git` or direct file tools |
| `pm-store/node-*/node.exe` | `GetSystemTimePreciseAsFileTime`, `WaitOnAddress` | Upstream Node 22+ requires Win10+; browser/MCP JS helpers unavailable on Win7 |
| `pm-store/ripgrep-*/rg.exe` | `WaitOnAddress`, `WakeByAddress*`, `ProcessPrng` | Hermes file-search tools fall back to Python search when `rg` cannot launch |
| `pm-store/py-spy-*/py-spy.exe`, `pm-store/just-*/just.exe` | `WaitOnAddress`, `WakeByAddress*`, `ProcessPrng` | Developer profiling / task-runner helpers; not required by CLI or gateway |
| `site-packages/winpty/` (`conpty.dll`, `OpenConsole.exe`, `_winpty.*.pyd`) | Windows 10 ConPTY (`CreatePseudoConsole`) | Interactive PTY terminal falls back to subprocess pipes on Win7 |
| `tools/cua-driver/` (`computer-use.exe`, `cua-driver.exe`) | `CreateFile2`, `GetPackageFamilyName`, `WaitOnAddress`, `ProcessPrng` | Desktop Computer Use requires Win10+; disabled gracefully on Win7 |
| `python/Scripts/*.exe`, `python/Lib/venv/scripts/nt/venv*launcher.exe` | `WaitOnAddress`, `WakeByAddress*` | Slim uses `bin/*.cmd` shims (`hermes.cmd`, `hermes-slim-setup.cmd`) invoking `python/python.exe` directly |

## Not covered yet
- The `--service` path (launchd/systemd/scheduled task) is not exercised in CI. Hosted runners
  have no login session for systemd user units, and installing services on them is noisy.
  Manual check per release: run `install.sh` / `install.ps1` on a real machine, reboot, and confirm `/health`.
- The interactive prompts are covered only through `ask()` unit tests, not a TTY driver.
- Telegram (phase 2).
