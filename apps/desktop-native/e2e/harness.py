#!/usr/bin/env python3
"""Isolated real-Hermes backend fixture for the native desktop E2E suite (stdlib only).

``backend()`` is a context manager that

1. creates a private temp home (``state/`` = HERMES_HOME, ``user/`` = HOME),
2. starts the in-process mock model (``mock_llm.MockServer``) on a free port,
3. writes ``config.yaml`` pointing the agent at it (manual approvals, no onboarding),
4. starts an unmanaged gateway for that home with ``hermes gateway attach --json --start``
   under a scrubbed environment (nothing of the caller's Hermes leaks in),
5. yields a ``Backend`` (``hermes_argv``, ``env``, ``attach_json``, ``mock_url``, ``wrapper``),
6. ALWAYS stops the gateway, kills any process still bound to the temp home and removes
   the directory -- on success, assertion failure, timeout, SIGINT and SIGTERM alike.

Every instance owns its own home and ports, so several run concurrently.

``python harness.py probe`` proves the fixture without any UI: one prompt round trip over
the gateway's WebSocket JSON-RPC protocol, then the approval flow, with wall times.

The interpreter that runs the gateway must be able to import its dependencies
(``aiohttp``, ``websockets``). ``NATIVE_E2E_PYTHON`` names one; otherwise the harness
picks the first of: the running interpreter, the dependency environment of the local
Hermes install (read-only use of its site-packages), the checkout's ``.venv``.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import http.client
import json
import os
import select
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import mock_llm

E2E_DIR = Path(__file__).resolve().parent
REPO_ROOT = E2E_DIR.parents[2]

GATEWAY_START_TIMEOUT = 180
CONFIG_TEMPLATE = """\
model: {{provider: custom, default: mock-model, base_url: "{mock_url}", context_length: 64000}}
approvals: {{mode: manual, timeout: 60}}
auxiliary: {{title_generation: {{enabled: false}}}}
onboarding: {{run: false}}
stt: {{enabled: false}}
"""


class HarnessError(RuntimeError):
    pass


# --------------------------------------------------------------------------- interpreter

def _can_run_gateway(python: str) -> bool:
    try:
        return subprocess.run([python, "-I", "-c", "import aiohttp, websockets"], capture_output=True,
                              timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def find_hermes_python() -> str:
    """An interpreter able to import the gateway's dependencies (see module docstring)."""
    named = os.environ.get("NATIVE_E2E_PYTHON")
    if named:
        if not _can_run_gateway(named):
            raise HarnessError(f"NATIVE_E2E_PYTHON={named} cannot import aiohttp + websockets")
        return named
    candidates = [sys.executable]
    # The developer's own install, read only to borrow its dependency environment's interpreter: this
    # stdlib tool runs before any Hermes import, and the gateway it starts gets a private HERMES_HOME.
    # health: allow HX001 -- locating the host install's interpreter from a test tool, never a profile path
    live_home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    environments = sorted(live_home.glob("installs/*/environments/*/venv/bin/python"),
                          key=lambda path: path.stat().st_mtime, reverse=True)
    candidates += [str(path) for path in environments]
    candidates += [str(REPO_ROOT / ".venv/bin/python")]
    main_checkout = _main_checkout()
    if main_checkout:
        candidates += [str(main_checkout / ".venv/bin/python"), str(main_checkout / ".venv-desktop/bin/python")]
    for candidate in candidates:
        if Path(candidate).exists() and _can_run_gateway(candidate):
            return candidate
    raise HarnessError("no interpreter with the gateway's dependencies found; set NATIVE_E2E_PYTHON "
                       f"(tried: {', '.join(candidates)})")


def _main_checkout() -> Path | None:
    """The primary checkout when REPO_ROOT is a linked git worktree (its ``.git`` is a file)."""
    marker = REPO_ROOT / ".git"
    if not marker.is_file():
        return None
    text = marker.read_text(encoding="utf-8").strip()
    if not text.startswith("gitdir:"):
        return None
    gitdir = Path(text.split(":", 1)[1].strip())
    return gitdir.parents[2] if gitdir.parent.name == "worktrees" else None


# --------------------------------------------------------------------------- websocket

class WebSocket:
    """Minimal RFC 6455 text client: enough for JSON-RPC against a loopback gateway."""

    def __init__(self, url: str, protocols: list):
        parts = urlsplit(url)
        self.sock = socket.create_connection((parts.hostname, parts.port or 80), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        request = (f"GET {path} HTTP/1.1\r\nHost: {parts.hostname}:{parts.port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                   f"Sec-WebSocket-Protocol: {', '.join(protocols)}\r\n\r\n")
        self.sock.sendall(request.encode())
        self.buffer = b""
        head = self._read_until(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].decode(errors="replace")
        if " 101 " not in status + " ":
            raise HarnessError(f"websocket upgrade refused: {status}")
        accept = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode(), usedforsecurity=False).digest())
        if accept not in head:
            raise HarnessError("websocket upgrade: bad Sec-WebSocket-Accept")

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self.buffer:
            data = self.sock.recv(65536)
            if not data:
                raise HarnessError("websocket closed during handshake")
            self.buffer += data
        head, self.buffer = self.buffer.split(marker, 1)
        return head

    def _read(self, count: int, deadline: float) -> bytes:
        while len(self.buffer) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            self.sock.settimeout(remaining)
            try:
                data = self.sock.recv(65536)
            except TimeoutError:
                raise TimeoutError from None
            if not data:
                raise HarnessError("websocket closed by the gateway")
            self.buffer += data
        out, self.buffer = self.buffer[:count], self.buffer[count:]
        return out

    def _send(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        if length < 126:
            header = struct.pack("!BB", 0x80 | opcode, 0x80 | length)
        elif length < 65536:
            header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, length)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, length)
        masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        self.sock.settimeout(10)
        self.sock.sendall(header + mask + masked)

    def send(self, text: str) -> None:
        self._send(0x1, text.encode())

    def recv(self, timeout: float) -> str:
        """The next text message; ``TimeoutError`` when none arrives in ``timeout`` seconds."""
        deadline = time.monotonic() + timeout
        message = b""
        while True:
            # A partial frame read that times out would desync the stream: only time out between frames.
            first = self._read(2, deadline)
            frame_deadline = max(deadline, time.monotonic() + 5)
            opcode, length = first[0] & 0x0F, first[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read(2, frame_deadline))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read(8, frame_deadline))[0]
            payload = self._read(length, frame_deadline)
            if opcode == 0x9:
                self._send(0xA, payload)
            elif opcode == 0x8:
                raise HarnessError(f"websocket closed by the gateway: {payload[2:].decode(errors='replace')}")
            elif opcode in (0x0, 0x1, 0x2):
                message += payload
                if first[0] & 0x80:
                    return message.decode()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._send(0x8, struct.pack("!H", 1000))
        with contextlib.suppress(OSError):
            self.sock.close()


class GatewayClient:
    """JSON-RPC over the gateway socket: requests, the event log, and server->client requests."""

    def __init__(self, attach: dict, trace=None):
        self.ws = WebSocket(attach["url"], attach["protocols"])
        self.events: list = []          # every notification frame, in arrival order
        self.server_requests: list = [] # gateway->client requests awaiting an answer
        self.responses: dict = {}
        self.trace = trace
        self._next = 0

    def _pump(self, timeout: float) -> None:
        frame = json.loads(self.ws.recv(timeout))
        if self.trace:
            self.trace(frame)
        if "method" in frame and "id" in frame:
            self.server_requests.append(frame)
        elif "method" in frame:
            self.events.append(frame)
        elif "id" in frame:
            self.responses[frame["id"]] = frame

    def request(self, method: str, timeout: float = 20, **params):
        self._next += 1
        request_id = f"e2e-{self._next}"
        self.ws.send(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}))
        deadline = time.monotonic() + timeout
        while request_id not in self.responses:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HarnessError(f"{method}: no response in {timeout}s")
            try:
                self._pump(remaining)
            except TimeoutError:
                raise HarnessError(f"{method}: no response in {timeout}s") from None
        reply = self.responses.pop(request_id)
        if "error" in reply:
            raise HarnessError(f"{method} failed: {json.dumps(reply['error'])}")
        return reply.get("result")

    def respond(self, server_request: dict, result: dict) -> None:
        self.ws.send(json.dumps({"jsonrpc": "2.0", "id": server_request["id"], "result": result}))

    def wait(self, what: str, predicate, timeout: float = 30):
        """Pump until ``predicate(self)`` is truthy and return its value."""
        deadline = time.monotonic() + timeout
        while True:
            value = predicate(self)
            if value:
                return value
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HarnessError(f"timed out after {timeout}s waiting for {what}; last events: "
                                   f"{json.dumps([event_type(e) for e in self.events[-12:]])}")
            with contextlib.suppress(TimeoutError):
                self._pump(remaining)

    def close(self) -> None:
        self.ws.close()


def event_type(frame: dict) -> str:
    params = frame.get("params") or {}
    return params.get("type") or frame.get("method") or ""


def event_payload(frame: dict) -> dict:
    params = frame.get("params") or {}
    payload = params.get("payload")
    return payload if isinstance(payload, dict) else params


def events_of(client: GatewayClient, kind: str, start: int = 0) -> list:
    return [event_payload(e) for e in client.events[start:] if event_type(e) == kind]


# --------------------------------------------------------------------------- backend

class TicketHelper:
    """A long-lived ``hermes gateway tickets --serve`` child: one JSON line in, one ticket out."""

    def __init__(self, backend: Backend) -> None:
        self.process = subprocess.Popen(
            [*backend.hermes_argv, "gateway", "tickets", "--serve"], env=backend.env, cwd=backend.user, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if self.process.stdin is None or self.process.stdout is None:
            raise HarnessError("the ticket helper has no pipes")
        self.stdin, self.stdout = self.process.stdin, self.process.stdout
        self.next_id = 0
        hello = self._line(60)
        if hello.get("type") != "hello":
            raise HarnessError(f"ticket helper did not start: {hello}")

    def alive(self) -> bool:
        return self.process.poll() is None

    def mint(self, timeout: float) -> str:
        self.next_id += 1
        self.stdin.write(json.dumps({"id": self.next_id, "purpose": "native-http"}) + "\n")
        self.stdin.flush()
        reply = self._line(timeout)
        if reply.get("id") != self.next_id or not reply.get("ok"):
            raise HarnessError(f"ticket refused: {reply.get('error')}")
        return reply["ticket"]

    def _line(self, timeout: float) -> dict:
        ready, _, _ = select.select([self.stdout], [], [], timeout)
        line = self.stdout.readline() if ready else ""
        if not line:
            raise HarnessError("the ticket helper stopped answering")
        return json.loads(line)


@dataclass
class Backend:
    root: Path
    home: Path
    user: Path
    python: str
    mock: mock_llm.MockServer
    env: dict
    hermes_argv: list
    wrapper: Path
    attach_json: dict = field(default_factory=dict)
    timings: dict = field(default_factory=dict)
    _tickets: TicketHelper | None = None

    @property
    def mock_url(self) -> str:
        return self.mock.url

    def hermes(self, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
        return subprocess.run([*self.hermes_argv, *args], env=self.env, cwd=self.user, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout, check=False)

    def attach(self, *flags: str, timeout: float = 60) -> dict:
        """A fresh single-use ticket (``url``, ``protocols``, ``endpoint``); one per connection."""
        result = self.hermes("gateway", "attach", "--json", *flags, timeout=timeout)
        lines = [line for line in result.stdout.splitlines() if line.startswith("{")]
        if result.returncode != 0 or not lines:
            raise HarnessError(f"gateway attach {' '.join(flags)} exited {result.returncode}:\n"
                               f"{result.stdout[-3000:]}\n{result.stderr[-3000:]}")
        attached = json.loads(lines[-1])
        profile = Path((attached.get("endpoint") or {}).get("profile_id") or "/")
        if not profile.resolve().is_relative_to(self.root.resolve()):
            raise HarnessError(f"attach answered for a foreign profile: {profile} (expected under {self.root})")
        return attached

    def refresh(self) -> None:
        """Re-read the endpoint after a gateway restart (its port and ticket helper are new)."""
        if self._tickets is not None:
            self._tickets.process.kill()
            self._tickets.process.wait(timeout=10)
            self._tickets = None
        self.attach_json = self.attach()

    def connect(self, trace=None) -> GatewayClient:
        return GatewayClient(self.attach(), trace=trace)

    def python_snippet(self, code: str, timeout: float = 60) -> str:
        """Run ``code`` in the isolated Hermes interpreter (same home, same checkout); its stdout.

        For seeding state through Hermes's own stores (a pairing request, memory entries)
        instead of writing their files by hand.
        """
        done = subprocess.run([self.python, "-c", code], env=self.env, cwd=self.user, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout, check=False)
        if done.returncode:
            raise HarnessError(f"seed snippet failed ({done.returncode}): {done.stderr.strip()[-400:]}")
        return done.stdout

    def rest(self, method: str, path: str, body=None, timeout: float = 30):
        """One call to the gateway's REST API, as the native app makes it: ``(status, parsed body)``.

        Every request carries a fresh single-use ``native-http`` ticket minted by a long-lived
        ``hermes gateway tickets --serve`` helper (one JSON line per ticket), and no ``Origin``.
        """
        if self._tickets is None or not self._tickets.alive():
            self._tickets = TicketHelper(self)
        ticket = self._tickets.mint(timeout)
        origin = urlsplit(self.attach_json["endpoint"]["api_origin"])
        connection = http.client.HTTPConnection(origin.hostname, origin.port, timeout=timeout)
        try:
            headers = {"Accept": "application/json", "X-Hermes-Gateway-Ticket": ticket}
            payload = None
            if body is not None:
                payload = json.dumps(body)
                headers["Content-Type"] = "application/json"
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            text = response.read().decode(errors="replace")
        finally:
            connection.close()
        try:
            return response.status, json.loads(text)
        except ValueError:
            return response.status, text

    def owned_pids(self) -> list:
        """Every live process whose environment names this temp home (the gateway and its children)."""
        needle = f"HERMES_HOME={self.home}".encode()
        pids = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit() or int(entry.name) == os.getpid():
                continue
            try:
                if needle in (entry / "environ").read_bytes().split(b"\0"):
                    pids.append(int(entry.name))
            except OSError:
                continue
        return pids


def _write_wrapper(path: Path, env: dict, argv: list) -> None:
    assignments = " ".join(f"{key}={shlex.quote(value)}" for key, value in env.items())
    path.write_text(f"#!/bin/sh\n# Isolated Hermes for the native desktop E2E suite (HERMES_DESKTOP_HERMES).\n"
                    f"exec env -i {assignments} {' '.join(shlex.quote(arg) for arg in argv)} \"$@\"\n", encoding="utf-8")
    path.chmod(0o700)


def _stop(backend: Backend) -> None:
    # SIGTERM is the gateway's own clean-stop path (0.2 s teardown); going through the
    # `hermes gateway stop` CLI would spend seconds importing Hermes to send the same signal.
    # The process scan also reaps children (tool subprocesses) and survives a missing pid file.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        pids = backend.owned_pids()
        if not pids:
            break
        for pid in pids:
            with contextlib.suppress(OSError):
                os.kill(pid, sig)
        deadline = time.monotonic() + 5
        while backend.owned_pids() and time.monotonic() < deadline:
            time.sleep(0.05)


def _start_gateway(instance: Backend) -> dict:
    """``attach --start`` until the gateway serves; its own start deadline is shorter than a loaded host needs."""
    deadline = time.monotonic() + GATEWAY_START_TIMEOUT
    while True:
        try:
            return instance.attach("--start", timeout=GATEWAY_START_TIMEOUT)
        except HarnessError as error:
            # `state: starting` means the gateway is still booting: asking again waits for the same process.
            if '"state":"starting"' not in str(error) or time.monotonic() >= deadline:
                raise


class _Terminated(BaseException):
    pass


@contextlib.contextmanager
def backend(*, keep: bool = False, slow_interval: float = 0.25, word_interval: float = 0.0, verbose: bool = False):
    """Yield a started ``Backend``; see the module docstring for the guarantees."""
    started = time.monotonic()
    python = find_hermes_python()
    root = Path(tempfile.mkdtemp(prefix="hermes-native-e2e-"))
    home, user = root / "state", root / "user"
    home.mkdir(mode=0o700)
    user.mkdir(mode=0o700)
    mock = mock_llm.MockServer(0, slow_interval=slow_interval, word_interval=word_interval, verbose=verbose).start()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8",
        "HOME": str(user), "HERMES_HOME": str(home), "HERMES_RUNTIME_DIR": str(home / "tools"),
        "PYTHONPATH": str(REPO_ROOT), "PYTHONDONTWRITEBYTECODE": "1",
        "OPENAI_API_KEY": "e2e-mock-key", "OPENAI_BASE_URL": mock.url,
    }
    (home / "config.yaml").write_text(CONFIG_TEMPLATE.format(mock_url=mock.url), encoding="utf-8")
    argv = [python, "-m", "hermes_cli.main"]
    wrapper = root / "hermes"
    _write_wrapper(wrapper, env, argv)
    instance = Backend(root=root, home=home, user=user, python=python, mock=mock, env=env, hermes_argv=argv,
                       wrapper=wrapper)

    def terminate(signum, _frame):
        raise _Terminated(signum)

    previous = {}
    with contextlib.suppress(ValueError):  # not the main thread: the caller owns signals
        for signum in (signal.SIGTERM, signal.SIGHUP):
            previous[signum] = signal.signal(signum, terminate)
    try:
        instance.attach_json = _start_gateway(instance)
        instance.timings["backend_start_s"] = round(time.monotonic() - started, 2)
        yield instance
    finally:
        stopping = time.monotonic()
        for signum, handler in previous.items():
            signal.signal(signum, signal.SIG_IGN)
        try:
            _stop(instance)
            mock.stop()
        finally:
            if keep:
                print(f"[harness] kept {root}", file=sys.stderr)
            else:
                shutil.rmtree(root, ignore_errors=True)
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        instance.timings["backend_stop_s"] = round(time.monotonic() - stopping, 2)


# --------------------------------------------------------------------------- probe

def open_session(client: GatewayClient) -> str:
    """Advertise server-request support and create a session the way a native client does."""
    description = client.request("runtime.describe")
    client.request("client.capabilities", server_requests=True)
    sources = description["session_create"]["sources"]
    source = next((name for name in ("desktop", "tui", "cli") if name in sources), sources[0])
    created = client.request("session.create", request_id=str(uuid.uuid4()), source=source)
    return created["session_id"]


def run_turn(client: GatewayClient, session_id: str, text: str, *, approve: str | None = None,
             timeout: float = 30) -> dict:
    """Submit ``text`` and wait for its ``message.complete``; answer one approval when asked to."""
    mark = len(client.events)
    client.request("prompt.submit", session_id=session_id, text=text, input_id=str(uuid.uuid4()))
    receipt = {"approval": None}
    if approve:
        # On the canonical socket an approval is an `approval.request` event answered by the
        # `approval.respond` RPC (prompt id + the turn's execution generation), not a server request.
        frame = client.wait("approval.request", lambda c: next(
            (e for e in c.events[mark:] if event_type(e) == "approval.request"), None), timeout)
        payload = event_payload(frame)
        receipt["approval"] = payload
        receipt["approval_result"] = client.request(
            "approval.respond", session_id=session_id, prompt_id=payload["prompt_id"], choice=approve,
            execution_generation=payload["execution_generation"])
    done = client.wait("message.complete", lambda c: events_of(c, "message.complete", mark), timeout)
    receipt["complete"] = done[-1]
    receipt["deltas"] = len(events_of(client, "message.delta", mark))
    receipt["text"] = done[-1].get("text") or "".join(
        str(delta.get("text") or delta.get("delta") or "") for delta in events_of(client, "message.delta", mark))
    return receipt


def interrupt_turn(client: GatewayClient, session_id: str, timeout: float = 30) -> dict:
    """Start the slow stream, Stop it after a few words, and return how the turn ended."""
    mark = len(client.events)
    client.request("prompt.submit", session_id=session_id, text=mock_llm.SLOW_STREAM_TRIGGER,
                   input_id=str(uuid.uuid4()))
    client.wait("three streamed words", lambda c: len(events_of(c, "message.delta", mark)) >= 3, timeout)
    start = next(e for e in client.events[mark:] if event_type(e) == "message.start")
    result = client.request("session.interrupt", session_id=session_id,
                            execution_generation=start["params"]["execution_generation"])
    done = client.wait("message.complete", lambda c: events_of(c, "message.complete", mark), timeout)[-1]
    streamed = "".join(str(delta.get("text") or "") for delta in events_of(client, "message.delta", mark))
    words = len(streamed.split())
    assert words < mock_llm.SLOW_WORDS, f"the slow stream ran to completion ({words} words): Stop did nothing"
    assert done.get("outcome") != "completed", done
    return {"interrupt_result": result, "outcome": done.get("outcome"), "status": done.get("status"),
            "words_before_stop": words}


def run_probe(*, keep: bool = False, trace: bool = False) -> tuple:
    """Prompt, approval and interrupt round trips; ``(timings, receipts)`` or an exception."""
    timings = {}
    receipts = {}
    began = time.monotonic()

    def show(frame):
        if trace:
            print("  <- " + json.dumps(frame)[:600], file=sys.stderr)

    with backend(keep=keep) as instance:
        timings["backend_start"] = instance.timings["backend_start_s"]
        step = time.monotonic()
        client = instance.connect(trace=show)
        try:
            session_id = open_session(client)
            timings["connect+session"] = round(time.monotonic() - step, 2)

            step = time.monotonic()
            hello = run_turn(client, session_id, "hello")
            timings["prompt_round_trip"] = round(time.monotonic() - step, 2)
            assert mock_llm.DEFAULT_REPLY in hello["text"], hello
            receipts["reply"] = hello["text"]

            step = time.monotonic()
            approval = run_turn(client, session_id, mock_llm.APPROVAL_COMMAND_TRIGGER, approve="once")
            timings["approval_round_trip"] = round(time.monotonic() - step, 2)
            assert mock_llm.APPROVAL_COMMAND in json.dumps(approval["approval"]), approval
            assert mock_llm.APPROVAL_DONE_REPLY in approval["text"], approval
            receipts["approval_request"] = approval["approval"]
            receipts["approval_reply"] = approval["text"]
            tool_results = [result for row in instance.mock.requests for result in row["tool_results"]]
            assert tool_results, "the approved command's tool result never reached the model"

            step = time.monotonic()
            receipts["interrupt"] = interrupt_turn(client, session_id)
            timings["interrupt_round_trip"] = round(time.monotonic() - step, 2)
            receipts["mock_requests"] = [
                {key: row.get(key) for key in ("turn", "prompt", "stream", "status", "aborted")}
                for row in instance.mock.requests]
        finally:
            client.close()
    timings["backend_stop"] = instance.timings["backend_stop_s"]
    timings["total"] = round(time.monotonic() - began, 2)
    assert not instance.root.exists(), f"temp home survived: {instance.root}"
    assert not instance.owned_pids(), "gateway processes survived the harness"
    return timings, receipts


def probe(args) -> int:
    timings, receipts = run_probe(keep=args.keep, trace=args.trace)
    print(json.dumps({"ok": True, "timings_s": timings, "receipts": receipts}, indent=2))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    probe_parser = commands.add_parser("probe", help="prompt + approval round trip against the isolated gateway")
    probe_parser.add_argument("--trace", action="store_true", help="print every gateway frame to stderr")
    probe_parser.add_argument("--keep", action="store_true", help="keep the temp home for inspection")
    probe_parser.set_defaults(run=probe)
    serve_parser = commands.add_parser("serve", help="start the backend, print its JSON, stop on stdin EOF")
    serve_parser.set_defaults(run=serve)
    args = parser.parse_args(argv)
    return args.run(args)


def serve(_args) -> int:
    with backend() as instance:
        print(json.dumps({"hermes_argv": instance.hermes_argv, "env": instance.env, "wrapper": str(instance.wrapper),
                          "attach_json": instance.attach_json, "mock_url": instance.mock_url,
                          "root": str(instance.root)}), flush=True)
        sys.stdin.read()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
