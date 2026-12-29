#!/usr/bin/env python3
"""Multi-metric visual parity engine for Electron Hermes vs Rust native Hermes.

Compares reference screenshots (Electron Hermes) against candidate screenshots
(Rust `hermes-desktop`) using five complementary metrics instead of naive pixel
diff alone:

  1. bw_outline_f1   (30%) -- Color-agnostic B&W Sobel UI outline F1 (r=6px)
  2. bw_box_iou      (25%) -- Color-agnostic B&W UI box Dice + spatial grid mass
  3. layout_profile  (15%) -- Color-agnostic X/Y edge projection cosine similarity
  4. ms_ssim         (15%) -- Multi-scale grayscale SSIM (1/2, 1/4, 1/8 scales)
  5. zone_palette    (15%) -- 16x10 spatial zone perceptual color fidelity

Also reports naive pixel accuracy for reference (not included in composite) and
generates 4-panel visual diagnostic PNGs:
  [ Electron Reference | Rust Candidate ]
  [ B&W Outline Diff   | B&W Box Diff   ]

Usage:
  python3 visual_parity.py compare REF.png CAND.png [--diff out.png]
  python3 visual_parity.py suite REF_DIR CAND_DIR --out REPORT_DIR [--pairs landing,conversation,...]
  python3 visual_parity.py strip BEFORE.png AFTER.png REF.png --out strip.png --title "Round 1"
  python3 visual_parity.py selftest
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

WEIGHTS = {
    "bw_outline_f1": 0.30,
    "bw_box_iou": 0.25,
    "layout_profile": 0.15,
    "ms_ssim": 0.15,
    "zone_palette": 0.15,
}

TOLERANCE_PX = 6
EDGE_FLOOR = 14.0
EDGE_PERCENTILE = 88.0


@dataclass
class ParityMetrics:
    name: str
    width: int
    height: int
    bw_outline_f1: float
    bw_outline_precision: float
    bw_outline_recall: float
    bw_box_iou: float
    bw_box_dice: float
    bw_grid_occupancy: float
    layout_profile: float
    layout_x: float
    layout_y: float
    ms_ssim: float
    zone_palette: float
    composite: float
    naive_pixel_pct: float
    ref_edge_density: float
    cand_edge_density: float


@dataclass
class LayoutAudit:
    name: str
    width: int
    height: int
    stage_x: int
    right_clip_rows: int
    right_clip_pct: float
    median_left_frac: float
    sidebar_bottom_gap: int
    failures: list[str]

    @property
    def ok(self) -> bool:
        return not self.failures


def load_rgb_array(path: Path, target_size: tuple[int, int] | None = None) -> np.ndarray:
    img = Image.open(path).convert("RGB")
    if target_size is not None and img.size != target_size:
        img = img.resize(target_size, Image.Resampling.LANCZOS)
    return np.asarray(img, dtype=np.float32)


def rgb_to_gray(rgb: np.ndarray) -> np.ndarray:
    return 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]


def box_blur_2d(arr: np.ndarray, rx: int, ry: int) -> np.ndarray:
    """Fast separable box filter via cumulative sums (exact, O(H*W))."""
    h, w = arr.shape
    # Horizontal pass
    pad_x = np.pad(arr, ((0, 0), (rx, rx)), mode="edge")
    csx = np.cumsum(np.pad(pad_x, ((0, 0), (1, 0)), mode="constant"), axis=1)
    kx = 2 * rx + 1
    horiz = (csx[:, kx:] - csx[:, :-kx]) / float(kx)
    # Vertical pass
    pad_y = np.pad(horiz, ((ry, ry), (0, 0)), mode="edge")
    csy = np.cumsum(np.pad(pad_y, ((1, 0), (0, 0)), mode="constant"), axis=0)
    ky = 2 * ry + 1
    out = (csy[ky:, :] - csy[:-ky, :]) / float(ky)
    return out[:h, :w]


def binary_dilate(mask: np.ndarray, rx: int, ry: int | None = None) -> np.ndarray:
    """Separable rectangular dilation using box_blur_2d (> 0)."""
    if ry is None:
        ry = rx
    if rx <= 0 and ry <= 0:
        return mask.copy()
    return box_blur_2d(mask.astype(np.float32), rx, ry) > 1e-6


def binary_erode(mask: np.ndarray, rx: int, ry: int | None = None) -> np.ndarray:
    """Separable rectangular erosion via dual dilation."""
    return ~binary_dilate(~mask, rx, ry)


def binary_close(mask: np.ndarray, rx: int, ry: int) -> np.ndarray:
    return binary_erode(binary_dilate(mask, rx, ry), rx, ry)


def sobel_magnitude(gray: np.ndarray) -> np.ndarray:
    p = np.pad(gray, 1, mode="edge")
    gx = (
        -p[:-2, :-2] + p[:-2, 2:]
        - 2.0 * p[1:-1, :-2] + 2.0 * p[1:-1, 2:]
        - p[2:, :-2] + p[2:, 2:]
    ) / 4.0
    gy = (
        -p[:-2, :-2] - 2.0 * p[:-2, 1:-1] - p[:-2, 2:]
        + p[2:, :-2] + 2.0 * p[2:, 1:-1] + p[2:, 2:]
    ) / 4.0
    return np.hypot(gx, gy)


def extract_bw_outlines(gray: np.ndarray) -> np.ndarray:
    """Extract crisp B&W UI element outlines (borders, dividers, text, buttons)."""
    grad = sobel_magnitude(gray)
    # Use absolute floor so flat regions stay clean; also cap threshold so faint
    # hairline panel dividers (e.g. #d8d8d8 on #f2f2f2 -> delta ~26 -> sobel ~13) survive.
    thresh = max(EDGE_FLOOR, min(28.0, float(np.percentile(grad, EDGE_PERCENTILE))))
    # Hairline 1px dividers between subtle tones (#eeeeee vs #f2f2f2 / #d8d8d8) have grad >= 10.
    strong = grad >= thresh
    # Also detect explicit axis-aligned divider lines (long horizontal/vertical gradients >= 8).
    p = np.pad(gray, 1, mode="edge")
    dv = np.abs(p[1:-1, 2:] - p[1:-1, :-2]) * 0.5
    dh = np.abs(p[2:, 1:-1] - p[:-2, 1:-1]) * 0.5
    v_line = (box_blur_2d((dv >= 6.0).astype(np.float32), 0, 24) > 0.65) & (dv >= 6.0)
    h_line = (box_blur_2d((dh >= 6.0).astype(np.float32), 24, 0) > 0.65) & (dh >= 6.0)
    return strong | v_line | h_line


def extract_bw_boxes(gray: np.ndarray, outlines: np.ndarray) -> np.ndarray:
    """Convert screenshot into solid B&W UI element boxes (buttons, pills, text blocks, cards)."""
    local_bg = box_blur_2d(gray, 24, 24)
    # Direction-aware foreground contrast prevents a 49x49 box blur from casting a false
    # positive ringing halo onto empty background next to dark text (or vice versa in dark mode),
    # while still capturing every filled card (delta ~13), button, pill, and text block.
    if float(np.median(gray)) > 128.0:
        fg = ((local_bg - gray) >= 9.0) | ((gray - local_bg) >= 16.0) | outlines
    else:
        fg = ((gray - local_bg) >= 9.0) | ((local_bg - gray) >= 16.0) | outlines
    # Fuse adjacent glyphs/icons into horizontal UI element boxes without merging across panes
    closed = binary_close(fg, rx=8, ry=4)
    return closed


def compute_outline_f1(ref_edges: np.ndarray, cand_edges: np.ndarray, r: int = TOLERANCE_PX) -> tuple[float, float, float]:
    ref_count = int(ref_edges.sum())
    cand_count = int(cand_edges.sum())
    if ref_count == 0 and cand_count == 0:
        return 100.0, 100.0, 100.0
    if ref_count == 0 or cand_count == 0:
        return 0.0, 0.0, 0.0
    ref_dil = binary_dilate(ref_edges, r)
    cand_dil = binary_dilate(cand_edges, r)
    precision = float((cand_edges & ref_dil).sum()) / cand_count
    recall = float((ref_edges & cand_dil).sum()) / ref_count
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return f1 * 100.0, precision * 100.0, recall * 100.0


def compute_box_similarity(ref_boxes: np.ndarray, cand_boxes: np.ndarray, r: int = TOLERANCE_PX) -> tuple[float, float, float]:
    ref_count = int(ref_boxes.sum())
    cand_count = int(cand_boxes.sum())
    if ref_count == 0 and cand_count == 0:
        return 100.0, 100.0, 100.0
    if ref_count == 0 or cand_count == 0:
        return 0.0, 0.0, 0.0
    ref_dil = binary_dilate(ref_boxes, r)
    cand_dil = binary_dilate(cand_boxes, r)
    p = float((cand_boxes & ref_dil).sum()) / cand_count
    rec = float((ref_boxes & cand_dil).sum()) / ref_count
    dice = (2.0 * p * rec / (p + rec)) if (p + rec) > 0 else 0.0

    # Spatial 32x20 grid occupancy overlap (each cell 40x40 on 1280x800)
    h, w = ref_boxes.shape
    gh, gw = 20, 32
    bh, bw = h // gh, w // gw
    rb = ref_boxes[: bh * gh, : bw * gw].reshape(gh, bh, gw, bw).mean(axis=(1, 3))
    cb = cand_boxes[: bh * gh, : bw * gw].reshape(gh, bh, gw, bw).mean(axis=(1, 3))
    denom = float(rb.sum() + cb.sum())
    grid_sim = (1.0 - float(np.abs(rb - cb).sum()) / denom) if denom > 1e-6 else 1.0
    grid_sim = max(0.0, min(1.0, grid_sim))

    combined = 0.55 * dice + 0.45 * grid_sim
    return combined * 100.0, dice * 100.0, grid_sim * 100.0


def _smooth_1d(v: np.ndarray, radius: int = 5) -> np.ndarray:
    k = np.ones(2 * radius + 1, dtype=np.float32) / float(2 * radius + 1)
    return np.convolve(np.pad(v, radius, mode="edge"), k, mode="valid")


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-8 and nb < 1e-8:
        return 1.0
    if na < 1e-8 or nb < 1e-8:
        return 0.0
    return max(0.0, min(1.0, float(np.dot(a, b) / (na * nb))))


def compute_layout_profile(ref_edges: np.ndarray, cand_edges: np.ndarray) -> tuple[float, float, float]:
    rx = _smooth_1d(ref_edges.mean(axis=0).astype(np.float32), radius=5)
    cx = _smooth_1d(cand_edges.mean(axis=0).astype(np.float32), radius=5)
    ry = _smooth_1d(ref_edges.mean(axis=1).astype(np.float32), radius=5)
    cy = _smooth_1d(cand_edges.mean(axis=1).astype(np.float32), radius=5)
    sx = _cosine(rx, cx)
    sy = _cosine(ry, cy)
    return (0.5 * sx + 0.5 * sy) * 100.0, sx * 100.0, sy * 100.0


def ssim_gray(a: np.ndarray, b: np.ndarray, radius: int = 5) -> float:
    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    mu_a = box_blur_2d(a, radius, radius)
    mu_b = box_blur_2d(b, radius, radius)
    mu_a2 = mu_a * mu_a
    mu_b2 = mu_b * mu_b
    mu_ab = mu_a * mu_b
    sig_a2 = np.maximum(0.0, box_blur_2d(a * a, radius, radius) - mu_a2)
    sig_b2 = np.maximum(0.0, box_blur_2d(b * b, radius, radius) - mu_b2)
    sig_ab = box_blur_2d(a * b, radius, radius) - mu_ab
    num = (2.0 * mu_ab + c1) * (2.0 * sig_ab + c2)
    den = (mu_a2 + mu_b2 + c1) * (sig_a2 + sig_b2 + c2)
    smap = num / np.maximum(den, 1e-8)
    return float(np.clip(smap.mean(), 0.0, 1.0))


def compute_ms_ssim(ref_gray: np.ndarray, cand_gray: np.ndarray) -> float:
    scores = []
    a, b = ref_gray, cand_gray
    for scale in (2, 4, 8):
        ha = (a.shape[0] // scale) * scale
        wa = (a.shape[1] // scale) * scale
        sa = a[:ha, :wa].reshape(ha // scale, scale, wa // scale, scale).mean(axis=(1, 3))
        sb = b[:ha, :wa].reshape(ha // scale, scale, wa // scale, scale).mean(axis=(1, 3))
        scores.append(ssim_gray(sa, sb, radius=4))
    return float(np.mean(scores)) * 100.0


def compute_zone_palette(ref_rgb: np.ndarray, cand_rgb: np.ndarray) -> float:
    """Compare median surface color across a 16x10 spatial grid using redmean perceptual distance."""
    h, w, _ = ref_rgb.shape
    gh, gw = 10, 16
    bh, bw = h // gh, w // gw
    rc = ref_rgb[: bh * gh, : bw * gw].reshape(gh, bh, gw, bw, 3)
    cc = cand_rgb[: bh * gh, : bw * gw].reshape(gh, bh, gw, bw, 3)
    rm = np.median(rc, axis=(1, 3))  # (10, 16, 3)
    cm = np.median(cc, axis=(1, 3))  # (10, 16, 3)
    rmean = 0.5 * (rm[:, :, 0] + cm[:, :, 0])
    dr = rm[:, :, 0] - cm[:, :, 0]
    dg = rm[:, :, 1] - cm[:, :, 1]
    db = rm[:, :, 2] - cm[:, :, 2]
    # Redmean perceptual RGB distance (range 0..765)
    dist = np.sqrt((2.0 + rmean / 256.0) * dr * dr + 4.0 * dg * dg + (2.0 + (255.0 - rmean) / 256.0) * db * db)
    # 0 -> 100%, 40 -> ~82%, 150 -> ~47%, 500 -> ~8%
    zone_sim = np.exp(-dist / 160.0)
    return float(zone_sim.mean()) * 100.0


def render_diff_panel(
    ref_rgb: np.ndarray,
    cand_rgb: np.ndarray,
    ref_edges: np.ndarray,
    cand_edges: np.ndarray,
    ref_boxes: np.ndarray,
    cand_boxes: np.ndarray,
    metrics: ParityMetrics,
    out_path: Path,
) -> None:
    """Write a 4-panel visual diagnostic PNG (half-scale 2x2 grid + header banner)."""
    h, w, _ = ref_rgb.shape
    tw, th = w // 2, h // 2

    def overlay(r_mask: np.ndarray, c_mask: np.ndarray) -> Image.Image:
        r_dil = binary_dilate(r_mask, TOLERANCE_PX)
        c_dil = binary_dilate(c_mask, TOLERANCE_PX)
        matched = (r_mask & c_dil) | (c_mask & r_dil)
        ref_only = r_mask & ~c_dil
        cand_only = c_mask & ~r_dil
        canvas = np.zeros((h, w, 3), dtype=np.uint8)
        canvas[:, :] = (16, 18, 24)
        canvas[ref_only] = (235, 72, 72)     # Red = missing from Rust (Electron only)
        canvas[cand_only] = (56, 198, 244)   # Cyan = extra in Rust (not in Electron)
        canvas[matched] = (242, 245, 248)    # White = matched structure
        return Image.fromarray(canvas).resize((tw, th), Image.Resampling.BILINEAR)

    p1 = Image.fromarray(ref_rgb.astype(np.uint8)).resize((tw, th), Image.Resampling.LANCZOS)
    p2 = Image.fromarray(cand_rgb.astype(np.uint8)).resize((tw, th), Image.Resampling.LANCZOS)
    p3 = overlay(ref_edges, cand_edges)
    p4 = overlay(ref_boxes, cand_boxes)

    banner_h = 52
    label_h = 22
    gap = 6
    total_w = tw * 2 + gap * 3
    total_h = banner_h + (th + label_h) * 2 + gap * 3
    out = Image.new("RGB", (total_w, total_h), (24, 26, 32))
    draw = ImageDraw.Draw(out)

    title = (
        f"{metrics.name}  |  COMPOSITE: {metrics.composite:.1f}%   "
        f"Outline F1: {metrics.bw_outline_f1:.1f}%  |  Box IoU: {metrics.bw_box_iou:.1f}%  |  "
        f"Layout: {metrics.layout_profile:.1f}%  |  MS-SSIM: {metrics.ms_ssim:.1f}%  |  "
        f"Palette: {metrics.zone_palette:.1f}%   (Naive px: {metrics.naive_pixel_pct:.1f}%)"
    )
    draw.text((12, 10), title, fill=(245, 247, 250))
    draw.text(
        (12, 30),
        "Legend (bottom panels): WHITE = matched B&W outline/box   |   RED = Electron only (missing in Rust)   |   CYAN = Rust only (extra)",
        fill=(180, 188, 200),
    )

    panels = [
        ("1. Reference: Original Electron Hermes", p1, gap, banner_h + gap),
        ("2. Candidate: Rust Native Hermes", p2, tw + gap * 2, banner_h + gap),
        (f"3. B&W Outlines Diff (F1 {metrics.bw_outline_f1:.1f}%, P {metrics.bw_outline_precision:.1f}%, R {metrics.bw_outline_recall:.1f}%)", p3, gap, banner_h + label_h + th + gap * 2),
        (f"4. B&W Box Placement Diff (Score {metrics.bw_box_iou:.1f}%, Dice {metrics.bw_box_dice:.1f}%, Grid {metrics.bw_grid_occupancy:.1f}%)", p4, tw + gap * 2, banner_h + label_h + th + gap * 2),
    ]
    for label, img, x, y in panels:
        draw.text((x + 4, y + 3), label, fill=(220, 226, 236))
        out.paste(img, (x, y + label_h))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.save(out_path)


def compare_pair(ref_path: Path, cand_path: Path, name: str | None = None, diff_path: Path | None = None) -> ParityMetrics:
    ref_img = Image.open(ref_path).convert("RGB")
    ref_size = ref_img.size
    ref_rgb = np.asarray(ref_img, dtype=np.float32)
    cand_rgb = load_rgb_array(cand_path, target_size=ref_size)
    h, w, _ = ref_rgb.shape

    ref_gray = rgb_to_gray(ref_rgb)
    cand_gray = rgb_to_gray(cand_rgb)

    ref_edges = extract_bw_outlines(ref_gray)
    cand_edges = extract_bw_outlines(cand_gray)
    ref_boxes = extract_bw_boxes(ref_gray, ref_edges)
    cand_boxes = extract_bw_boxes(cand_gray, cand_edges)

    outline_f1, outline_p, outline_r = compute_outline_f1(ref_edges, cand_edges)
    box_score, box_dice, grid_occ = compute_box_similarity(ref_boxes, cand_boxes)
    layout_score, layout_x, layout_y = compute_layout_profile(ref_edges, cand_edges)
    ms_ssim_score = compute_ms_ssim(ref_gray, cand_gray)
    palette_score = compute_zone_palette(ref_rgb, cand_rgb)

    composite = (
        WEIGHTS["bw_outline_f1"] * outline_f1
        + WEIGHTS["bw_box_iou"] * box_score
        + WEIGHTS["layout_profile"] * layout_score
        + WEIGHTS["ms_ssim"] * ms_ssim_score
        + WEIGHTS["zone_palette"] * palette_score
    )

    naive = float((np.max(np.abs(ref_rgb - cand_rgb), axis=2) <= 15.0).mean()) * 100.0

    m = ParityMetrics(
        name=name or ref_path.stem,
        width=w,
        height=h,
        bw_outline_f1=round(outline_f1, 2),
        bw_outline_precision=round(outline_p, 2),
        bw_outline_recall=round(outline_r, 2),
        bw_box_iou=round(box_score, 2),
        bw_box_dice=round(box_dice, 2),
        bw_grid_occupancy=round(grid_occ, 2),
        layout_profile=round(layout_score, 2),
        layout_x=round(layout_x, 2),
        layout_y=round(layout_y, 2),
        ms_ssim=round(ms_ssim_score, 2),
        zone_palette=round(palette_score, 2),
        composite=round(composite, 2),
        naive_pixel_pct=round(naive, 2),
        ref_edge_density=round(float(ref_edges.mean()) * 100.0, 2),
        cand_edge_density=round(float(cand_edges.mean()) * 100.0, 2),
    )

    if diff_path is not None:
        render_diff_panel(ref_rgb, cand_rgb, ref_edges, cand_edges, ref_boxes, cand_boxes, m, diff_path)
    return m


def make_milestone_strip(before_path: Path, after_path: Path, ref_path: Path, out_path: Path, title: str) -> None:
    """Create a 3-column Before | After | Electron Reference comparison strip."""
    tw, th = 480, 300
    imgs = [
        ("Before (Rust)", Image.open(before_path).convert("RGB").resize((tw, th), Image.Resampling.LANCZOS)),
        ("After (Rust)", Image.open(after_path).convert("RGB").resize((tw, th), Image.Resampling.LANCZOS)),
        ("Target (Electron)", Image.open(ref_path).convert("RGB").resize((tw, th), Image.Resampling.LANCZOS)),
    ]
    banner_h, label_h, gap = 36, 22, 8
    canvas = Image.new("RGB", (tw * 3 + gap * 4, banner_h + label_h + th + gap * 2), (24, 26, 32))
    draw = ImageDraw.Draw(canvas)
    draw.text((12, 10), title, fill=(245, 247, 250))
    for i, (label, img) in enumerate(imgs):
        x = gap + i * (tw + gap)
        draw.text((x + 4, banner_h + 2), label, fill=(210, 218, 230))
        canvas.paste(img, (x, banner_h + label_h))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path)


def print_table(results: list[ParityMetrics]) -> float:
    hdr = f"{'surface':18} {'COMP':>6}  {'OutF1':>6} {'BoxIoU':>6} {'LayPrf':>6} {'MSSSIM':>6} {'Palett':>6}  {'NaivePx':>7}"
    print(hdr)
    print("-" * len(hdr))
    for r in results:
        print(
            f"{r.name:18} {r.composite:5.1f}%  "
            f"{r.bw_outline_f1:5.1f}% {r.bw_box_iou:5.1f}% {r.layout_profile:5.1f}% "
            f"{r.ms_ssim:5.1f}% {r.zone_palette:5.1f}%  {r.naive_pixel_pct:6.1f}%"
        )
    mean_comp = float(np.mean([r.composite for r in results])) if results else 0.0
    print("-" * len(hdr))
    print(
        f"{'MEAN':18} {mean_comp:5.1f}%  "
        f"{np.mean([r.bw_outline_f1 for r in results]):5.1f}% "
        f"{np.mean([r.bw_box_iou for r in results]):5.1f}% "
        f"{np.mean([r.layout_profile for r in results]):5.1f}% "
        f"{np.mean([r.ms_ssim for r in results]):5.1f}% "
        f"{np.mean([r.zone_palette for r in results]):5.1f}%  "
        f"{np.mean([r.naive_pixel_pct for r in results]):6.1f}%"
    )
    return round(mean_comp, 2)


def detect_chats_divider_x(rgb: np.ndarray) -> int:
    """Locate the vertical Chats dock divider around 36%..54% of window width (DPI-independent)."""
    h, w, _ = rgb.shape
    lo, hi = max(120, int(w * 0.36)), min(w - 120, int(w * 0.54))
    if hi <= lo + 4:
        return max(0, w // 3)
    band = rgb[h // 4 : (3 * h) // 4, lo:hi].mean(axis=2)
    # A crisp 1px vertical hairline has low column mean relative to its neighbors.
    col_mean = band.mean(axis=0)
    local_bg = np.median(col_mean)
    dips = local_bg - col_mean
    best = int(np.argmax(dips))
    return lo + best if dips[best] >= 6.0 else int(w * 0.42)


def audit_chat_screenshot(
    path: Path,
    name: str | None = None,
    expect_dense_sidebar: bool = False,
) -> LayoutAudit:
    """Detect real-world layout regressions missed by sterile reference fixtures:
    1. Right-edge clipping of transcript bubbles/cards past the frame border.
    2. Severe horizontal shift / dead left negative-space void in the chat stage.
    3. Hardcoded sidebar session-list truncation leaving a dead bottom void on tall windows.
    """
    rgb = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
    h, w, _ = rgb.shape
    stage_x = detect_chats_divider_x(rgb)
    y0, y1 = min(68, h // 6), max(h - 125, h // 2)
    x0, x1 = min(stage_x + 12, w - 30), max(w - 10, stage_x + 20)
    band = rgb[y0:y1, x0:x1]
    bg = np.median(band.reshape(-1, 3), axis=0)
    fg = np.max(np.abs(band - bg), axis=2) > 14.0

    # Check 1: content pixels slamming into the rightmost 6px interior edge of the stage.
    clip_strip = fg[:, -6:].any(axis=1)
    active_rows = fg.any(axis=1)
    active_count = int(active_rows.sum())
    right_clip_rows = int(clip_strip.sum())
    right_clip_pct = (right_clip_rows / max(1, active_count)) * 100.0

    # Check 2: horizontal placement / left negative-space void across active transcript rows.
    stage_w = max(1, x1 - x0)
    left_fracs = [int(np.argmax(fg[r])) / stage_w for r in range(fg.shape[0]) if active_rows[r]]
    median_left_frac = float(np.median(left_fracs)) if left_fracs else 0.0

    # Check 3: on tall windows with dense sessions, sidebar rows should fill toward the bottom.
    sidebar_bottom_gap = 0
    if expect_dense_sidebar and h >= 840 and stage_x > 260:
        sb_y0, sb_y1 = 300, h - 55
        sb = rgb[sb_y0:sb_y1, 215 : stage_x - 16].mean(axis=2)
        dark_rows = (sb < 175.0).any(axis=1)
        last_rel = int(np.where(dark_rows)[0][-1]) if dark_rows.any() else 0
        sidebar_bottom_gap = (sb_y1 - sb_y0) - last_rel

    failures: list[str] = []
    if right_clip_rows >= 20 or (active_count >= 40 and right_clip_pct >= 5.0):
        failures.append(f"right_edge_clip ({right_clip_rows} rows, {right_clip_pct:.1f}%)")
    if median_left_frac > 0.62:
        failures.append(f"left_negative_space_void (median_left={median_left_frac * 100:.1f}%)")
    if expect_dense_sidebar and sidebar_bottom_gap > 110:
        failures.append(f"sidebar_bottom_void ({sidebar_bottom_gap}px dead space)")

    return LayoutAudit(
        name=name or path.stem,
        width=w,
        height=h,
        stage_x=stage_x,
        right_clip_rows=right_clip_rows,
        right_clip_pct=round(right_clip_pct, 1),
        median_left_frac=round(median_left_frac, 3),
        sidebar_bottom_gap=sidebar_bottom_gap,
        failures=failures,
    )


def build_stress_fixtures(base_fixture: Path) -> list[tuple[str, str, bool, dict]]:
    """Build realistic stress fixtures covering wide tool names, cron bubbles, tables, and 25+ chats."""
    base = json.loads(base_fixture.read_text(encoding="utf-8"))
    cron_msg = (
        "Cronjob Response (job_id: 6f3b2d2a)\n------------\n\n"
        "Cron 'zae-guest-archive' failed: path resolves outside workspace "
        "(/home/niteris/.hermes/cron/output/6f3b2d2a-long-filename-without-spaces-overflow.log).\n"
        "See full output under ~/dev/hermes/logs/cron/6f3b2d2a.log with `hermes cron pause 6f3b2d2a`.\n\n"
        'To stop or manage this reminder, reply "stop reminder".'
    )
    sessions = [
        {
            "session_id": f"stress-s-{i}",
            "title": f"fbuild-work · Dec 28 {20 - i % 12:02d}:{(i * 7) % 60:02d}",
            "last_active_at": 1700000000 - i * 3600,
            "running": i == 0,
        }
        for i in range(25)
    ]

    def make(items: list[dict], title: str) -> dict:
        fx = json.loads(json.dumps(base))
        fx["theme"] = "light"
        fx["page"] = "chat"
        fx["sessions"] = json.loads(json.dumps(sessions))
        fx["sessions"][2]["session_id"] = fx["active"]["session_id"]
        fx["sessions"][2]["title"] = title
        fx["active"]["title"] = title
        fx["active"]["running"] = False
        fx["active"]["items"] = items
        return fx

    tool_cron = make(
        [
            {
                "kind": "tool",
                "id": "t-long",
                "name": "mcp_very_long_tool_name_" + "x" * 90,
                "context": "aws s3 cp /home/niteris/videos/archive-master-4k-h265-final.mp4 s3://bucket/" + "y" * 160,
                "status": "done",
                "duration_s": 4.2,
            },
            {"kind": "user", "text": cron_msg, "pending": False},
            {"kind": "user", "text": cron_msg, "pending": False},
        ],
        "Archive Ben Swanson video to S3",
    )
    wide_table = make(
        [
            {
                "kind": "assistant",
                "text": (
                    "| " + " | ".join(f"Col{i}" for i in range(9)) + " |\n|"
                    + "---|" * 9 + "\n| "
                    + " | ".join(f"longvalue_{i}_abcdef" for i in range(9)) + " |\n\n"
                    "```\n" + "A" * 220 + "\n```"
                ),
                "streaming": False,
            },
            {"kind": "user", "text": cron_msg, "pending": False},
        ],
        "Wide table and code block",
    )
    compact_url = make(
        [
            {
                "kind": "user",
                "text": "Inspect https://example.com/" + "segment/" * 28 + "report.json and summarize.",
                "pending": False,
            },
            {
                "kind": "assistant",
                "text": "Checked the long URL cleanly without overflowing the transcript column.",
                "streaming": False,
            },
        ],
        "Compact viewport long URL",
    )
    return [
        ("long_tool_and_cron", "1280x908", True, tool_cron),
        ("wide_table_and_code", "1280x908", True, wide_table),
        ("compact_long_url", "1024x700", False, compact_url),
        ("wide_viewport_dense", "1600x960", True, tool_cron),
    ]


def run_stress_audit(binary: Path, base_fixture: Path, out_dir: Path | None = None) -> int:
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        work = out_dir if out_dir is not None else Path(td)
        work.mkdir(parents=True, exist_ok=True)
        audits: list[LayoutAudit] = []
        for name, size, dense_sb, fx in build_stress_fixtures(base_fixture):
            fx_path = work / f"{name}.json"
            png_path = work / f"{name}.png"
            fx_path.write_text(json.dumps(fx, indent=2), encoding="utf-8")
            subprocess.run(
                [str(binary), "--fixture", str(fx_path), "--screenshot", str(png_path), "--size", size],
                check=True,
                timeout=30,
                capture_output=True,
            )
            audits.append(audit_chat_screenshot(png_path, name=name, expect_dense_sidebar=dense_sb))

    print(f"{'stress_case':22} {'SIZE':>9} {'CLIP':>6} {'LVOID':>6} {'SBGAP':>6}  STATUS")
    print("-" * 72)
    failed = 0
    for a in audits:
        status = "PASS" if a.ok else "FAIL: " + "; ".join(a.failures)
        if not a.ok:
            failed += 1
        print(
            f"{a.name:22} {a.width}x{a.height:<4} "
            f"{a.right_clip_rows:5d}r {a.median_left_frac * 100:5.1f}% {a.sidebar_bottom_gap:4d}px  {status}"
        )
    return 1 if failed else 0


def run_selftest() -> int:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        # Build a synthetic UI screenshot with sidebar, topbar, centered card, footer
        base = np.full((400, 640, 3), (242, 242, 242), dtype=np.uint8)
        base[:, :120] = (234, 234, 234)
        base[:, 120:122] = (200, 200, 200)
        base[370:, :] = (230, 230, 230)
        base[160:220, 220:540] = (255, 255, 255)
        base[160:162, 220:540] = (180, 180, 180)
        base[218:220, 220:540] = (180, 180, 180)
        base[160:220, 220:222] = (180, 180, 180)
        base[160:220, 538:540] = (180, 180, 180)
        base[180:200, 240:420] = (0, 0, 242)

        # Slightly shifted (3px) + slightly warmer tone (should score high!)
        shifted = np.roll(base, 3, axis=1)
        shifted = np.clip(shifted.astype(np.int16) - 4, 0, 255).astype(np.uint8)

        # Completely wrong layout (dark full-width bar, no sidebar)
        wrong = np.full((400, 640, 3), (13, 17, 23), dtype=np.uint8)
        wrong[0:40, :] = (30, 40, 60)
        wrong[300:390, 20:620] = (25, 35, 50)

        # Blank screen
        blank = np.full((400, 640, 3), (255, 255, 255), dtype=np.uint8)

        for fname, arr in (("base.png", base), ("shifted.png", shifted), ("wrong.png", wrong), ("blank.png", blank)):
            Image.fromarray(arr).save(p / fname)

        m_id = compare_pair(p / "base.png", p / "base.png", name="identical")
        m_sh = compare_pair(p / "base.png", p / "shifted.png", name="shifted_3px")
        m_wr = compare_pair(p / "base.png", p / "wrong.png", name="wrong_layout")
        m_bl = compare_pair(p / "base.png", p / "blank.png", name="blank")
        print_table([m_id, m_sh, m_wr, m_bl])
        assert m_id.composite == 100.0, f"identical must be 100%, got {m_id.composite}"
        assert m_sh.composite >= 92.0, f"3px shift should be >= 92%, got {m_sh.composite}"
        assert m_wr.composite < 45.0, f"wrong layout should be < 45%, got {m_wr.composite}"
        assert m_bl.composite < 35.0, f"blank should be < 35%, got {m_bl.composite}"

        # Audit selftest: right-clipped shifted bubble must FAIL; centered bubble must PASS.
        clipped = np.full((900, 1280, 3), (244, 244, 244), dtype=np.uint8)
        clipped[:, 540:542] = (210, 210, 210)
        clipped[120:420, 1140:1278] = (220, 220, 224)  # bubble pushed off right edge
        clipped[140:400, 1160:1276] = (40, 40, 48)
        Image.fromarray(clipped).save(p / "clipped.png")
        a_bad = audit_chat_screenshot(p / "clipped.png", name="clipped")
        assert not a_bad.ok, f"clipped layout must fail audit, got {a_bad}"

        clean = np.full((900, 1280, 3), (244, 244, 244), dtype=np.uint8)
        clean[:, 540:542] = (210, 210, 210)
        clean[120:260, 620:1180] = (225, 225, 230)
        clean[320:820, 230:480] = (40, 40, 48)
        Image.fromarray(clean).save(p / "clean.png")
        a_ok = audit_chat_screenshot(p / "clean.png", name="clean", expect_dense_sidebar=True)
        assert a_ok.ok, f"clean layout must pass audit, got {a_ok}"

        print("SELFTEST PASSED")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Multi-metric visual parity comparator.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("compare")
    c.add_argument("ref", type=Path)
    c.add_argument("cand", type=Path)
    c.add_argument("--name", default=None)
    c.add_argument("--diff", type=Path, default=None)

    s = sub.add_parser("suite")
    s.add_argument("ref_dir", type=Path)
    s.add_argument("cand_dir", type=Path)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--pairs", default="", help="Comma-separated stems (default: intersection of *.png)")

    st = sub.add_parser("strip")
    st.add_argument("before", type=Path)
    st.add_argument("after", type=Path)
    st.add_argument("ref", type=Path)
    st.add_argument("--out", type=Path, required=True)
    st.add_argument("--title", default="Milestone Comparison")

    au = sub.add_parser("audit")
    au.add_argument("image", type=Path)
    au.add_argument("--dense-sidebar", action="store_true")

    sa = sub.add_parser("stress-audit")
    sa.add_argument("--bin", dest="binary", type=Path, required=True)
    sa.add_argument("--base-fixture", type=Path, required=True)
    sa.add_argument("--out", type=Path, default=None)

    sub.add_parser("selftest")

    args = parser.parse_args(argv)
    if args.cmd == "selftest":
        return run_selftest()
    if args.cmd == "audit":
        res = audit_chat_screenshot(args.image, expect_dense_sidebar=args.dense_sidebar)
        print(json.dumps(asdict(res), indent=2))
        return 0 if res.ok else 1
    if args.cmd == "stress-audit":
        return run_stress_audit(args.binary, args.base_fixture, args.out)
    if args.cmd == "compare":
        m = compare_pair(args.ref, args.cand, name=args.name, diff_path=args.diff)
        print_table([m])
        print(json.dumps(asdict(m), indent=2))
        return 0
    if args.cmd == "strip":
        make_milestone_strip(args.before, args.after, args.ref, args.out, args.title)
        print(f"wrote {args.out}")
        return 0
    if args.cmd == "suite":
        args.out.mkdir(parents=True, exist_ok=True)
        if args.pairs:
            stems = [x.strip() for x in args.pairs.split(",") if x.strip()]
        else:
            refs = {p.stem for p in args.ref_dir.glob("*.png")}
            cands = {p.stem for p in args.cand_dir.glob("*.png")}
            stems = sorted(refs & cands)
        if not stems:
            print(f"No matching PNG pairs between {args.ref_dir} and {args.cand_dir}", file=sys.stderr)
            return 2
        from concurrent.futures import ThreadPoolExecutor

        jobs = []
        for stem in stems:
            rp = args.ref_dir / f"{stem}.png"
            cp = args.cand_dir / f"{stem}.png"
            if not rp.is_file() or not cp.is_file():
                print(f"SKIP {stem}: missing {rp if not rp.is_file() else cp}", file=sys.stderr)
                continue
            jobs.append((rp, cp, stem, args.out / f"{stem}.diff.png"))
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(jobs)))) as pool:
            results = list(pool.map(lambda j: compare_pair(j[0], j[1], name=j[2], diff_path=j[3]), jobs))
        mean_comp = print_table(results)
        summary = {
            "mean_composite": mean_comp,
            "weights": WEIGHTS,
            "surfaces": [asdict(r) for r in results],
        }
        (args.out / "report.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
