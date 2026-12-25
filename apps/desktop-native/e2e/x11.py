#!/usr/bin/env python3
"""Private Xvfb + a stdlib X11 client that injects real input (XTEST) and reads pixels.

The native desktop UI has no input-injection API and no accessibility tree, so a click
is only real when the X server delivers it. This module speaks just enough of the X11
core protocol over the server's unix socket to drive a window on a private ``Xvfb``:

* ``Xvfb.start()``          a server on a free display >= 90, torn down on exit
* ``Display.find_window()`` the app's top-level window (no window manager runs)
* ``Display.click/move/key/type_text``  synthesized through the XTEST extension
* ``Display.screenshot()``  root-window pixels as an ``Image`` (GetImage, ZPixmap)
* ``Image.save_png / pixel / count / find`` pixel assertions without any decoder

X11 scale is fixed at 1.0, so every coordinate is a framebuffer pixel.
"""
from __future__ import annotations

import contextlib
import os
import socket
import struct
import subprocess
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

KEYSYMS = {
    "Return": 0xFF0D, "Escape": 0xFF1B, "BackSpace": 0xFF08, "Tab": 0xFF09, "Delete": 0xFFFF,
    "Left": 0xFF51, "Up": 0xFF52, "Right": 0xFF53, "Down": 0xFF54, "Home": 0xFF50, "End": 0xFF57,
    "Page_Up": 0xFF55, "Page_Down": 0xFF56, "Shift_L": 0xFFE1, "Control_L": 0xFFE3, "Alt_L": 0xFFE9,
    "space": 0x20,
}
KEY_PRESS, KEY_RELEASE, BUTTON_PRESS, BUTTON_RELEASE, MOTION_NOTIFY = 2, 3, 4, 5, 6


class X11Error(RuntimeError):
    pass


@dataclass(frozen=True)
class Window:
    id: int
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class Image:
    """Top-down ``width * height`` pixels, 4 bytes each in B, G, R, X order."""
    width: int
    height: int
    bgrx: bytes

    def pixel(self, x: int, y: int) -> tuple:
        offset = (y * self.width + x) * 4
        return self.bgrx[offset + 2], self.bgrx[offset + 1], self.bgrx[offset]

    def crop(self, x: int, y: int, width: int, height: int) -> Image:
        x, y = max(0, x), max(0, y)
        width, height = min(width, self.width - x), min(height, self.height - y)
        rows = [self.bgrx[((y + row) * self.width + x) * 4:((y + row) * self.width + x + width) * 4]
                for row in range(height)]
        return Image(width, height, b"".join(rows))

    def count(self, rgb: tuple, tolerance: int = 0) -> int:
        """How many pixels are within ``tolerance`` per channel of ``rgb``."""
        red, green, blue = rgb
        if tolerance == 0:
            needle = bytes((blue, green, red))
            return sum(1 for i in range(0, len(self.bgrx), 4) if self.bgrx[i:i + 3] == needle)
        data = self.bgrx
        return sum(1 for i in range(0, len(data), 4)
                   if abs(data[i] - blue) <= tolerance and abs(data[i + 1] - green) <= tolerance
                   and abs(data[i + 2] - red) <= tolerance)

    def find(self, rgb: tuple, tolerance: int = 0) -> tuple | None:
        """Bounding box ``(x0, y0, x1, y1)`` of the pixels matching ``rgb``, or ``None``."""
        red, green, blue = rgb
        data, width = self.bgrx, self.width
        xs, ys = [], []
        for i in range(0, len(data), 4):
            if (abs(data[i] - blue) <= tolerance and abs(data[i + 1] - green) <= tolerance
                    and abs(data[i + 2] - red) <= tolerance):
                index = i // 4
                xs.append(index % width)
                ys.append(index // width)
        return (min(xs), min(ys), max(xs), max(ys)) if xs else None

    def differing(self, other: Image) -> int:
        """Pixels that differ from ``other`` (same size required)."""
        if (self.width, self.height) != (other.width, other.height):
            return self.width * self.height
        if self.bgrx == other.bgrx:
            return 0
        a, b = self.bgrx, other.bgrx
        return sum(1 for i in range(0, len(a), 4) if a[i:i + 3] != b[i:i + 3])

    def save_png(self, path) -> Path:
        rgb = bytearray(self.width * self.height * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = self.bgrx[2::4], self.bgrx[1::4], self.bgrx[0::4]
        stride = self.width * 3
        raw = b"".join(b"\0" + rgb[row * stride:(row + 1) * stride] for row in range(self.height))

        def chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 3))
                         + chunk(b"IEND", b""))
        return path


class Xvfb:
    """A private X server. ``with Xvfb.start() as server: server.display`` -> ``":93"``."""

    def __init__(self, number: int, process: subprocess.Popen):
        self.number = number
        self.process = process

    @property
    def display(self) -> str:
        return f":{self.number}"

    @classmethod
    def start(cls, width: int = 1280, height: int = 800, first: int = 90, last: int = 189) -> Xvfb:
        for number in range(first, last + 1):
            socket_path = Path(f"/tmp/.X11-unix/X{number}")
            if socket_path.exists() or Path(f"/tmp/.X{number}-lock").exists():
                continue
            process = subprocess.Popen(
                ["Xvfb", f":{number}", "-screen", "0", f"{width}x{height}x24", "-nolisten", "tcp"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
            deadline = time.monotonic() + 10
            # A concurrent run can win the same number: then this server exits and the next one is tried.
            while process.poll() is None and time.monotonic() < deadline:
                if socket_path.exists() and _accepts(socket_path):
                    return cls(number, process)
                time.sleep(0.02)
            with contextlib.suppress(OSError):
                process.kill()
            process.wait(timeout=5)
        raise X11Error(f"no free X display in :{first}..:{last}")

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)

    def __enter__(self) -> Xvfb:
        return self

    def __exit__(self, *_exc) -> None:
        self.stop()


def _accepts(socket_path: Path) -> bool:
    probe = socket.socket(socket.AF_UNIX)
    try:
        probe.connect(str(socket_path))
        return True
    except OSError:
        return False
    finally:
        probe.close()


class Display:
    """One client connection to an X server (little-endian wire, no authorization)."""

    def __init__(self, display: str):
        number = int(display.lstrip(":").split(".")[0])
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(10)
        self.sock.connect(f"/tmp/.X11-unix/X{number}")
        self.sock.sendall(struct.pack("<BxHHHHxx", 0x6C, 11, 0, 0, 0))
        head = self._read(8)
        status, _reason, _major, _minor, extra = struct.unpack("<BBHHH", head)
        body = self._read(extra * 4)
        if status != 1:
            raise X11Error(f"X server refused the connection: {body[:64]!r}")
        vendor_length, = struct.unpack_from("<H", body, 16)
        screens, formats = body[20], body[21]
        self.min_keycode, self.max_keycode = body[26], body[27]
        offset = 32 + ((vendor_length + 3) & ~3) + formats * 8
        if not screens:
            raise X11Error("X server has no screen")
        self.root, = struct.unpack_from("<I", body, offset)
        self.width, self.height = struct.unpack_from("<HH", body, offset + 20)
        self.xtest = self._query_extension("XTEST")
        self._keymap = None

    # ---- wire ---------------------------------------------------------------------------

    def _read(self, count: int) -> bytes:
        chunks = []
        while count:
            data = self.sock.recv(min(count, 1 << 20))
            if not data:
                raise X11Error("X server closed the connection")
            chunks.append(data)
            count -= len(data)
        return b"".join(chunks)

    def _send(self, opcode: int, data: int, payload: bytes = b"") -> None:
        payload += b"\0" * (-len(payload) % 4)
        self.sock.sendall(struct.pack("<BBH", opcode, data, 1 + len(payload) // 4) + payload)

    def _reply(self) -> bytes:
        """The next reply, skipping events; an X error raises."""
        while True:
            packet = self._read(32)
            if packet[0] == 1:
                extra, = struct.unpack_from("<I", packet, 4)
                return packet + self._read(extra * 4)
            if packet[0] == 0:
                code, _seq, resource, minor, major = struct.unpack_from("<BHIHB", packet, 1)
                raise X11Error(f"X error {code} (request {major}.{minor}, resource {resource:#x})")

    def _query_extension(self, name: str) -> int:
        encoded = name.encode()
        self._send(98, 0, struct.pack("<Hxx", len(encoded)) + encoded)
        reply = self._reply()
        if not reply[8]:
            raise X11Error(f"X server lacks the {name} extension")
        return reply[9]

    def sync(self) -> None:
        """Round trip: every request sent so far has been processed by the server."""
        self._send(43, 0)  # GetInputFocus
        self._reply()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.close()

    # ---- windows ------------------------------------------------------------------------

    def children(self, window: int | None = None) -> list:
        self._send(15, 0, struct.pack("<I", window or self.root))
        reply = self._reply()
        count, = struct.unpack_from("<H", reply, 16)
        return list(struct.unpack_from(f"<{count}I", reply, 32))

    def geometry(self, window: int) -> Window:
        self._send(14, 0, struct.pack("<I", window))
        reply = self._reply()
        x, y, width, height = struct.unpack_from("<hhHH", reply, 12)
        return Window(window, x, y, width, height)

    def is_viewable(self, window: int) -> bool:
        self._send(3, 0, struct.pack("<I", window))
        return self._reply()[26] == 2

    def find_window(self, timeout: float = 15, min_size: int = 64) -> Window:
        """The mapped top-level window, once one exists (the app under test is the only client)."""
        deadline = time.monotonic() + timeout
        while True:
            for child in reversed(self.children()):
                with contextlib.suppress(X11Error):
                    if self.is_viewable(child):
                        found = self.geometry(child)
                        if found.width >= min_size and found.height >= min_size:
                            return found
            if time.monotonic() >= deadline:
                raise X11Error(f"no mapped window appeared within {timeout}s")
            time.sleep(0.05)

    def focus(self, window: int) -> None:
        """Give ``window`` the keyboard focus (no window manager does it); it receives FocusIn."""
        self._send(42, 1, struct.pack("<II", window, 0))  # revert-to PointerRoot, CurrentTime
        self.sync()

    # ---- input --------------------------------------------------------------------------

    def _fake(self, kind: int, detail: int, x: int = 0, y: int = 0) -> None:
        self._send(self.xtest, 2, struct.pack("<BBxxIIxxxxxxxxhhxxxxxxxB", kind, detail, 0, 0, x, y, 0))

    def move(self, x: int, y: int) -> None:
        self._fake(MOTION_NOTIFY, 0, x, y)
        self.sync()

    def click(self, x: int, y: int, button: int = 1, hold: float = 0.03) -> None:
        """Move, press and release at root coordinates, letting the app see each step in its own frame."""
        self.move(x, y)
        time.sleep(hold)
        self._fake(BUTTON_PRESS, button)
        self.sync()
        time.sleep(hold)
        self._fake(BUTTON_RELEASE, button)
        self.sync()

    def scroll(self, x: int, y: int, clicks: int) -> None:
        """Wheel ``clicks`` notches at (x, y): positive scrolls down."""
        self.move(x, y)
        button = 5 if clicks > 0 else 4
        for _ in range(abs(clicks)):
            self._fake(BUTTON_PRESS, button)
            self._fake(BUTTON_RELEASE, button)
        self.sync()

    def _keycode(self, keysym: int) -> tuple:
        """``(keycode, needs_shift)`` for a keysym from the server's keyboard mapping."""
        if self._keymap is None:
            count = self.max_keycode - self.min_keycode + 1
            self._send(101, 0, struct.pack("<BBxx", self.min_keycode, count))
            reply = self._reply()
            per = reply[1]
            syms = struct.unpack_from(f"<{count * per}I", reply, 32)
            self._keymap = {}
            for index in range(count):
                for level in range(min(per, 2)):
                    sym = syms[index * per + level]
                    # The first keycode wins, except that an unshifted one replaces a shifted one.
                    if sym and (sym not in self._keymap or (self._keymap[sym][1] and level == 0)):
                        self._keymap[sym] = (self.min_keycode + index, level == 1)
        found = self._keymap.get(keysym)
        if found is None:
            raise X11Error(f"no keycode produces keysym {keysym:#x}")
        return found

    def key(self, name: str, *, modifiers: tuple = ()) -> None:
        """Press and release a named key (``Return``, ``Escape``, ``a``...) with held modifiers."""
        keysym = KEYSYMS.get(name) or ord(name)
        keycode, shift = self._keycode(keysym)
        held = [self._keycode(KEYSYMS[modifier])[0] for modifier in modifiers]
        if shift:
            held.append(self._keycode(KEYSYMS["Shift_L"])[0])
        for code in held:
            self._fake(KEY_PRESS, code)
        self._fake(KEY_PRESS, keycode)
        self._fake(KEY_RELEASE, keycode)
        for code in reversed(held):
            self._fake(KEY_RELEASE, code)
        self.sync()

    def type_text(self, text: str, delay: float = 0.004) -> None:
        for char in text:
            self.key("Return" if char == "\n" else char)
            if delay:
                time.sleep(delay)

    # ---- pixels -------------------------------------------------------------------------

    def screenshot(self, window: Window | None = None) -> Image:
        """The root window's pixels, cropped to ``window`` when given."""
        x, y, width, height = (window.x, window.y, window.width, window.height) if window else (
            0, 0, self.width, self.height)
        x, y = max(0, x), max(0, y)
        width, height = min(width, self.width - x), min(height, self.height - y)
        self._send(73, 2, struct.pack("<IhhHHI", self.root, x, y, width, height, 0xFFFFFFFF))
        reply = self._reply()
        data = reply[32:32 + width * height * 4]
        if len(data) != width * height * 4:
            raise X11Error(f"GetImage returned {len(reply) - 32} bytes for {width}x{height} (depth {reply[1]})")
        return Image(width, height, data)


def child_env(display: str, base: dict | None = None) -> dict:
    """The environment for an app that must use this X display (never Wayland)."""
    env = dict(os.environ if base is None else base)
    env["DISPLAY"] = display
    for name in ("WAYLAND_DISPLAY", "WAYLAND_SOCKET"):
        env.pop(name, None)
    return env
