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

# 5. Mandatory Stress & Geometric Defect Audit Gate (MUST PASS — catches clipping, scroll drift, negative-space voids)
(cd "$WT" && nix develop --command python3 apps/desktop-native/e2e/visual_parity.py \
  stress-audit --bin apps/desktop-native/target/debug/hermes-desktop \
  --base-fixture apps/desktop-native/fixtures/conversation.json)

# 6. Audit any individual live or golden screenshot for right-edge clipping / left void / sidebar truncation
(cd "$WT" && nix develop --command python3 apps/desktop-native/e2e/visual_parity.py \
  audit --dense-sidebar "$SCREENSHOT.png")

# 7. Generate Before | After | Target milestone strip
(cd "$WT" && nix develop --command python3 apps/desktop-native/e2e/visual_parity.py \
  strip "$BEFORE.png" "$AFTER.png" "$REF.png" --out "$STRIP.png" --title "Round N")
```

## Mandatory Stress & Defect Audit Gate (Why Sterile Fixtures Alone Are Not Enough)

Pairwise similarity against clean single-message / empty-state fixtures at `1280×800` **can score ≥ 95% while hiding catastrophic real-world regressions**:
- A single long tool name, wide markdown table, or unbroken path inside `ScrollArea::vertical` expands `ScrollArea`'s `content_size.x`; on the next frame `f.available_width()` inside the scroll area inflates past the viewport and `centered_column` shoves every bubble/reply hundreds of pixels off the right edge, leaving a massive left negative-space desert.
- Hardcoded scroll height ceilings (e.g. `420px`) look fine with 1 chat at `1280×800` but leave dead whitespace on tall windows (`908px+`) with 20–200 chats.

Therefore **every milestone and closeout MUST pass `visual_parity.py stress-audit`** across dense real-world fixtures (`long_tool_and_cron`, `wide_table_and_code`, `compact_long_url`, `wide_viewport_dense`) at `1024×700`, `1280×908`, and `1600×960`:
1. **`right_edge_clip`**: fails if foreground ink/cards slam into the right interior border of the chat frame (`>= 20` rows or `>= 5%` of active rows).
2. **`left_negative_space_void`**: fails if median row left-offset exceeds `62%` of stage width.
3. **`sidebar_bottom_void`**: fails if a dense (`>= 15` sessions) sidebar leaves `> 110px` of dead bottom void on tall windows (`H >= 840`).

### Native Layout Invariants (`kernal_api::gfx` / `egui`)
- **Viewport-lock scroll columns**: Always capture `stage_w = f.available_width()` **before** entering `ctx.scroll(...)`, compute `col_w` and `gutter` from `stage_w`, and render inside `RegionStyle::new().width(col_w)` — NEVER call `f.centered_column(...)` inside a `ScrollArea`.
- **Bound every horizontal row inside transcripts**: Always truncate horizontal headers (`fit(f, name, ...)`) and cap cards/bubbles against explicit `col_w` (`max-width: min(100%, max(376px, 60%))` matching Electron Portal).
- **Dynamic tall-window scroll heights**: Size multi-item scroll containers against `(f.available_height() - margin).max(ROW_H)`, never a hardcoded pixel cap like `420.0`.

## Coarse-to-Fine Top-5 Parity Loop

Repeat until mean composite similarity across all core surfaces reaches **≥ 95.0%** **AND** `visual_parity.py stress-audit` passes 100%:

1. **Explore**: Run `visual_parity.py suite`, visually inspect every 4-panel diff PNG (`*.diff.png`) — RED = missing from Rust, CYAN = extra in Rust, WHITE = matched. Rank the **top 5 highest-impact structural/visual deltas** (coarse shell/chrome/palette first, then chat/sidebar/composer geometry, then secondary pages, then fine spacing/typography/icons).
2. **Track**: File **5 native GitHub sub-issues** under the parity Meta Issue (`gh issue create --parent <META>` + verify `sub_issues`).
3. **Implement**: Fix all 5 items in `apps/desktop-native` (extending `kernal_api::gfx` cleanly on its branch only when a genuine facade primitive is missing). Rebless `e2e/golden/` and keep `soldr cargo test` + `e2e/run.py --all` green.
4. **Measure & Milestone**: Re-run `visual_parity.py suite`, generate Before/After/Target milestone strips, close all 5 sub-issues with commit hashes and metric deltas, and update the Meta Issue with the updated scorecard and milestone visuals.
