#!/usr/bin/env python3
"""Fixture snapshot layer: render every ``fixtures/*.json`` offline and compare with a golden PNG.

    hermes-desktop --fixture F --screenshot out.png --size 1280x800

runs the real view code through the CPU rasterizer with no window and no gateway, so a
layout or colour regression shows up as a pixel diff in a couple of seconds.

    python3 snapshots.py              # compare, write a contact sheet, exit 1 on any diff
    python3 snapshots.py --update     # rebless: copy the fresh renders over e2e/golden/
    python3 snapshots.py chat settings   # only fixtures whose stem contains one of the words

A render that is byte-identical to its golden passes at once. Otherwise pixels are compared
with a small per-channel tolerance (decoded by ImageMagick when present, else by a pure-Python
PNG decoder) and the fixture passes while at most ``--max-diff`` pixels differ. Review output lands in a scratch directory:
``index.html`` (golden / actual / diff side by side) and ``contact.png``.
"""
from __future__ import annotations

import argparse
import html
import json
import shutil
import struct
import subprocess
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import common

RENDER_TIMEOUT = 60
DEFAULT_FUZZ_PERCENT = 2.0
DEFAULT_MAX_DIFF = 200  # of 1,024,000 pixels: antialiasing noise, not a moved widget


@dataclass
class Result:
    name: str
    status: str            # ok | diff | new | error | updated
    detail: str = ""
    seconds: float = 0.0
    diff_pixels: int = 0
    actual: Path | None = None
    golden: Path | None = None
    diff: Path | None = None

    @property
    def passed(self) -> bool:
        return self.status in ("ok", "updated")


def _sub(line: bytearray, _previous: bytearray, channels: int) -> None:
    for i in range(channels, len(line)):
        line[i] = (line[i] + line[i - channels]) & 0xFF


def _up(line: bytearray, previous: bytearray, _channels: int) -> None:
    for i, above in enumerate(previous):
        line[i] = (line[i] + above) & 0xFF


def _average(line: bytearray, previous: bytearray, channels: int) -> None:
    for i, above in enumerate(previous):
        left = line[i - channels] if i >= channels else 0
        line[i] = (line[i] + ((left + above) >> 1)) & 0xFF


def _paeth(line: bytearray, previous: bytearray, channels: int) -> None:
    for i, up in enumerate(previous):
        left = line[i - channels] if i >= channels else 0
        upper_left = previous[i - channels] if i >= channels else 0
        estimate = left + up - upper_left
        pa, pb, pc = abs(estimate - left), abs(estimate - up), abs(estimate - upper_left)
        line[i] = (line[i] + (left if pa <= pb and pa <= pc else up if pb <= pc else upper_left)) & 0xFF


# PNG row filter type -> in-place reconstruction (type 0 stores the row as is).
_UNFILTER = {1: _sub, 2: _up, 3: _average, 4: _paeth}


def decode_png(path: Path) -> tuple:
    """``(width, height, channels, bytes)`` of an 8-bit RGB/RGBA non-interlaced PNG."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise common.E2EError(f"{path} is not a PNG")
    offset, idat, header = 8, [], None
    while offset < len(data):
        length, kind = struct.unpack_from(">I4s", data, offset)
        body = data[offset + 8:offset + 8 + length]
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat.append(body)
        offset += 12 + length
    if header is None:
        raise common.E2EError(f"{path}: PNG without IHDR")
    width, height, depth, colour, _compression, _filter, interlace = header
    if depth != 8 or colour not in (2, 6) or interlace:
        raise common.E2EError(f"{path}: unsupported PNG (depth {depth}, colour type {colour}, interlace {interlace})")
    channels = 3 if colour == 2 else 4
    stride = width * channels
    raw = zlib.decompress(b"".join(idat))
    out = bytearray(height * stride)
    previous = bytearray(stride)
    for row in range(height):
        start = row * (stride + 1)
        line = bytearray(raw[start + 1:start + 1 + stride])
        unfilter = _UNFILTER.get(raw[start])
        if unfilter:
            unfilter(line, previous, channels)
        out[row * stride:(row + 1) * stride] = line
        previous = line
    return width, height, channels, bytes(out)


def load_rgb(path: Path) -> tuple:
    """``(width, height, rgb bytes)``; ImageMagick decodes when present, else the decoder above."""
    tool = shutil.which("magick")
    if tool:
        width, height = struct.unpack_from(">II", path.read_bytes()[:24], 16)
        result = subprocess.run([tool, str(path), "-alpha", "off", "-depth", "8", "rgb:-"], capture_output=True,
                                timeout=RENDER_TIMEOUT, check=False)
        if result.returncode == 0 and len(result.stdout) == width * height * 3:
            return width, height, result.stdout
    width, height, channels, data = decode_png(path)
    if channels == 4:
        rgb = bytearray(width * height * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = data[0::4], data[1::4], data[2::4]
        data = bytes(rgb)
    return width, height, data


def pixel_diff(golden: Path, actual: Path, diff: Path, fuzz_percent: float) -> int:
    """Pixels where any channel differs by more than the tolerance; also writes a highlighted diff image.

    Counted here, not by ``compare -metric AE``: ImageMagick 7.1.2 reports a weighted fraction there.
    """
    gw, gh, gdata = load_rgb(golden)
    aw, ah, adata = load_rgb(actual)
    if (gw, gh) != (aw, ah):
        raise common.E2EError(f"size changed: golden {gw}x{gh}, actual {aw}x{ah}")
    limit = int(255 * fuzz_percent / 100)
    stride = gw * 3
    count = 0
    for start in range(0, len(gdata), stride):
        grow, arow = gdata[start:start + stride], adata[start:start + stride]
        if grow == arow:
            continue
        for i in range(0, stride, 3):
            if (abs(grow[i] - arow[i]) > limit or abs(grow[i + 1] - arow[i + 1]) > limit
                    or abs(grow[i + 2] - arow[i + 2]) > limit):
                count += 1
    tool = shutil.which("compare")
    if count and tool:
        subprocess.run([tool, "-fuzz", f"{fuzz_percent}%", str(golden), str(actual), str(diff)],
                       capture_output=True, timeout=RENDER_TIMEOUT, check=False)
    return count


def run_fixture(binary: Path, fixture: Path, out_dir: Path, args) -> Result:
    name = fixture.stem
    actual = out_dir / f"{name}.png"
    golden = common.GOLDEN_DIR / f"{name}.png"
    started = time.monotonic()
    result = Result(name=name, status="ok", actual=actual, golden=golden)
    try:
        actual.unlink(missing_ok=True)
        size = f"{common.SIZE[0]}x{common.SIZE[1]}"
        render = subprocess.run([str(binary), "--fixture", str(fixture), "--screenshot", str(actual), "--size", size],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=RENDER_TIMEOUT,
                                check=False)
        if render.returncode != 0 or not actual.is_file():
            raise common.E2EError(f"render exited {render.returncode}: {(render.stderr or render.stdout)[-600:]}")
        if args.update:
            if not golden.is_file() or golden.read_bytes() != actual.read_bytes():
                common.GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(actual, golden)
                result.status = "updated"
        elif not golden.is_file():
            result.status, result.detail = "new", "no golden yet: run with --update after reviewing the render"
        elif golden.read_bytes() != actual.read_bytes():
            diff = out_dir / f"{name}.diff.png"
            result.diff_pixels = pixel_diff(golden, actual, diff, args.fuzz)
            result.diff = diff if diff.is_file() else None
            if result.diff_pixels > args.max_diff:
                result.status = "diff"
                result.detail = f"{result.diff_pixels} pixels differ (allowed {args.max_diff})"
            else:
                result.detail = f"{result.diff_pixels} pixels within tolerance"
    except (common.E2EError, subprocess.TimeoutExpired, OSError) as error:
        result.status, result.detail = "error", str(error)
    result.seconds = round(time.monotonic() - started, 2)
    return result


def write_contact_sheet(results: list, out_dir: Path) -> Path:
    rows = []
    for result in results:
        cells = []
        for label, path in (("golden", result.golden), ("actual", result.actual), ("diff", result.diff)):
            if path and path.is_file():
                shown = path
                if path.parent != out_dir:  # keep the sheet self-contained
                    shown = out_dir / f"{result.name}.golden.png"
                    shutil.copyfile(path, shown)
                cells.append(f'<td><div class="label">{label}</div><a href="{shown.name}">'
                             f'<img src="{shown.name}" loading="lazy"></a></td>')
            else:
                cells.append(f'<td class="none">no {label}</td>')
        rows.append(f'<tr class="{result.status}"><th>{html.escape(result.name)}<br><span>{result.status}</span>'
                    f'<br><small>{html.escape(result.detail)}</small><br><small>{result.seconds}s</small></th>'
                    f'{"".join(cells)}</tr>')
    page = f"""<!doctype html><meta charset="utf-8"><title>hermes-desktop fixture snapshots</title>
<style>
body {{ background:#0d1117; color:#c9d1d9; font:13px system-ui,sans-serif; margin:16px }}
table {{ border-collapse:collapse }} td,th {{ border:1px solid #30363d; padding:8px; vertical-align:top }}
th {{ text-align:left; min-width:160px }} img {{ width:420px; display:block }} .label {{ color:#8b949e }}
tr.ok span,tr.updated span {{ color:#3fb950 }} tr.diff span,tr.error span {{ color:#f85149 }}
tr.new span {{ color:#d29922 }} .none {{ color:#484f58 }}
</style><h1>hermes-desktop fixture snapshots</h1><table>{"".join(rows)}</table>"""
    index = out_dir / "index.html"
    index.write_text(page, encoding="utf-8")
    montage = shutil.which("montage") or shutil.which("magick")
    rendered = [result for result in results if result.actual and result.actual.is_file()]
    if montage and rendered:
        command = [montage] + (["montage"] if Path(montage).name == "magick" else [])
        for result in rendered:
            command += ["-label", f"{result.name} [{result.status}]", str(result.actual)]
        command += ["-tile", "2x", "-geometry", "640x400+6+6", "-background", "#20262e", "-fill", "#c9d1d9",
                    str(out_dir / "contact.png")]
        subprocess.run(command, capture_output=True, timeout=120, check=False)
    return index


def run(args) -> tuple:
    """``(passed, results, timings)``; importable by ``run.py``."""
    timings = {}
    binary, timings["build"] = common.app_binary(build=not args.no_build, profile=args.profile)
    fixtures = sorted(common.FIXTURES_DIR.glob("*.json"))
    if args.only:
        fixtures = [path for path in fixtures if any(word in path.stem for word in args.only)]
    if not fixtures:
        raise common.E2EError(f"no fixtures match in {common.FIXTURES_DIR}")
    out_dir = common.artifacts_dir("snapshots")
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=min(len(fixtures), args.jobs)) as pool:
        results = list(pool.map(lambda fixture: run_fixture(binary, fixture, out_dir, args), fixtures))
    timings["render+compare"] = round(time.monotonic() - started, 2)
    stems = {path.stem for path in sorted(common.FIXTURES_DIR.glob("*.json"))}
    for orphan in sorted(common.GOLDEN_DIR.glob("*.png")):
        if orphan.stem not in stems:
            results.append(Result(name=orphan.stem, status="error", golden=orphan,
                                  detail="golden has no fixture: delete it (git rm) or restore the fixture"))
    index = write_contact_sheet(results, out_dir)
    timings["contact_sheet"] = round(time.monotonic() - started - timings["render+compare"], 2)
    return all(result.passed for result in results), results, {**timings, "index": str(index)}


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("only", nargs="*", help="only fixtures whose name contains one of these words")
    parser.add_argument("--update", action="store_true", help="rebless: overwrite goldens with the fresh renders")
    parser.add_argument("--no-build", action="store_true", help="use the existing binary as is")
    parser.add_argument("--profile", default="debug", choices=("debug", "release"))
    parser.add_argument("--jobs", type=int, default=16)
    parser.add_argument("--fuzz", type=float, default=DEFAULT_FUZZ_PERCENT, help="per-channel tolerance in percent")
    parser.add_argument("--max-diff", type=int, default=DEFAULT_MAX_DIFF, help="differing pixels still accepted")
    parser.add_argument("--json", action="store_true", help="print machine-readable results")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    add_arguments(parser)
    args = parser.parse_args(argv)
    try:
        passed, results, timings = run(args)
    except common.E2EError as error:
        print(f"snapshots: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"ok": passed, "timings_s": timings, "results": [
            {"name": r.name, "status": r.status, "detail": r.detail, "seconds": r.seconds} for r in results]}, indent=2))
    else:
        for result in results:
            print(f"  {result.status:8} {result.name:32} {result.seconds:5.2f}s  {result.detail}")
        print(f"snapshots: {sum(r.passed for r in results)}/{len(results)} ok, build {timings['build']}s, "
              f"render+compare {timings['render+compare']}s -> {timings['index']}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
