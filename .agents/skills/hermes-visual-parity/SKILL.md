---
name: hermes-visual-parity
description: Capture Electron Hermes vs Rust native UI screenshots and drive iterative 95%+ visual parity rounds.
---

# Hermes Visual Parity Skill

Use this skill when migrating or polishing the native Rust UI (`apps/desktop-native`) to achieve visual parity with the reference Electron Hermes desktop app (`apps/desktop` on `main`). It covers bounded headless screenshot capture of both apps, multi-metric color-agnostic B&W outline/box comparison, and the coarse-to-fine top-5 GitHub meta/sub-issue iteration loop.

## Prerequisites

- Reference Electron checkout (read-only, e.g. `/home/niteris/dev/talos-hq/hermes-slim`) with `apps/desktop/dist/` built and `node_modules/.bin/tsx` + `electron` installed.
- Rust native UI worktree (e.g. `/home/niteris/.clud/worktrees/hermes-slim-wt-rust-ui`) with `soldr` on `PATH`.
- `Xvfb` on `PATH` and Nix devShell (`nix develop`) providing Python 3 + `PIL` + `numpy`.
- Isolated Hermes gateway Python interpreter (`HERMES_DESKTOP_PYTHON` / `harness.find_hermes_python()`).

## Hardening Rules (Never Unbounded Waits)

1. Always launch Electron with `--ozone-platform=x11`, `SHELL=/bin/sh`, `detached: true`, and `WAYLAND_DISPLAY` unset — otherwise Electron either re-execs itself onto a dead DevTools port or blocks its main thread inside `bash -ilc` on a PTY.
2. Always wrap every capture command with BOTH an internal JS watchdog timer (`process.exit(2)`) AND an outer `timeout --kill-after=5 <seconds>` wrapper, and use `AbortSignal.timeout(1000)` on every DevTools HTTP fetch.
3. Always kill the entire detached process group (`process.kill(-proc.pid, 'SIGKILL')`), reap sandbox gateway daemons (`stopSandboxGatewayDaemons`), and stop `Xvfb` on exit/signal.

## Metrics (`apps/desktop-native/e2e/visual_parity.py`)

Naive pixel comparison over-penalizes minor antialiasing/font shifts AND inflates blank screens that match a uniform background. Instead, score every `(electron_ref.png, rust_cand.png)` pair with five orthogonal metrics (70% color-agnostic structural B&W geometry + 30% luminance/palette):

| Metric | Weight | What it measures |
|---|---|---|
| `bw_outline_f1` | 30% | Color-agnostic B&W Sobel + hairline-divider outline F1 (tolerance `r=6px`) |
| `bw_box_iou` | 25% | Color-agnostic B&W UI element box Dice + 32×20 spatial grid occupancy |
| `layout_profile` | 15% | Color-agnostic X & Y B&W edge projection cosine similarity (rails, columns, bars) |
| `ms_ssim` | 15% | Multi-scale grayscale luminance SSIM (`1/2`, `1/4`, `1/8` scales) |
| `zone_palette` | 15% | 16×10 spatial zone perceptual color fidelity (redmean ΔE) |

Naive pixel match `%` is printed alongside for reference only (never in the composite).

## Commands

```bash
# 1. Verify the metric engine self-test
(cd "$WT" && nix develop --command python3 apps/desktop-native/e2e/visual_parity.py selftest)

# 2. Capture Electron Hermes reference screenshots (1280x800, bounded timeout)
(cd "$MAIN_REPO" && timeout --kill-after=5 115 env HERMES_DESKTOP_PYTHON="$PY" \
  ./node_modules/.bin/tsx "$CAPTURE_SCRIPT" "$REF_DIR")

# 3. Render matched Rust native UI screenshots (1280x800 offline CPU rasterizer)
(cd "$WT/apps/desktop-native" && soldr cargo build --bin hermes-desktop)
"$WT/apps/desktop-native/target/debug/hermes-desktop" \
  --fixture "$FIXTURE.json" --screenshot "$CAND_DIR/$NAME.png" --size 1280x800

# 4. Score suite and generate 4-panel diff PNGs (Ref | Cand | B&W Outlines | B&W Boxes)
(cd "$WT" && nix develop --command python3 apps/desktop-native/e2e/visual_parity.py \
  suite "$REF_DIR" "$CAND_DIR" --out "$REPORT_DIR")

# 5. Generate Before | After | Target milestone strip
(cd "$WT" && nix develop --command python3 apps/desktop-native/e2e/visual_parity.py \
  strip "$BEFORE.png" "$AFTER.png" "$REF.png" --out "$STRIP.png" --title "Round N")
```

## Coarse-to-Fine Top-5 Parity Loop

Repeat until mean composite similarity across all core surfaces reaches **≥ 95.0%**:

1. **Explore**: Run `visual_parity.py suite`, visually inspect every 4-panel diff PNG (`*.diff.png`) — RED = missing from Rust, CYAN = extra in Rust, WHITE = matched. Rank the **top 5 highest-impact structural/visual deltas** (coarse shell/chrome/palette first, then chat/sidebar/composer geometry, then secondary pages, then fine spacing/typography/icons).
2. **Track**: File **5 native GitHub sub-issues** under the parity Meta Issue (`gh issue create --parent <META>` + verify `sub_issues`).
3. **Implement**: Fix all 5 items in `apps/desktop-native` (extending `kernal_api::gfx` cleanly on its branch only when a genuine facade primitive is missing). Rebless `e2e/golden/` and keep `soldr cargo test` + `e2e/run.py --all` green.
4. **Measure & Milestone**: Re-run `visual_parity.py suite`, generate Before/After/Target milestone strips, close all 5 sub-issues with commit hashes and metric deltas, and update the Meta Issue with the updated scorecard and milestone visuals.
