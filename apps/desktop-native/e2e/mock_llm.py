#!/usr/bin/env python3
"""Deterministic OpenAI-compatible mock model for the native desktop E2E suite.

Stdlib only. Serves just enough of ``/v1`` for an isolated Hermes gateway
configured with ``model: {provider: custom, base_url: http://127.0.0.1:<port>/v1}``:

    GET  /v1/models             -> {"data": [{"id": "mock-model", ...}]}
    POST /v1/chat/completions   -> SSE stream (``stream: true``) or one JSON body
    GET  /__mock/requests       -> what the mock was asked (test witness)

The reply is chosen from the text of the LAST user message; a scripted tool
call is emitted only until its tool result follows that message, so a trigger
that stays in history never loops.

    (no trigger)                  the canned DEFAULT_REPLY
    E2E_APPROVAL_COMMAND_TRIGGER  terminal(command=APPROVAL_COMMAND) -> the
                                  gateway raises an approval under approvals.mode=manual
    E2E_BLOCKING_CLARIFY_TRIGGER  clarify(questions=[...]) -> a clarify card
    E2E_PROVIDER_FAILURE_TRIGGER  HTTP 401 invalid_api_key
    E2E_SLOW_STREAM_TRIGGER       SLOW_WORDS words, one per --slow-interval (Stop/interrupt)
    E2E_MARKDOWN_TRIGGER          headings, a list, a table-free fenced code block

Run ``mock_llm.py --port 0``: the first stdout line is ``{"port": N, "url": ...}``.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast

DEFAULT_REPLY = "Hello from the mock inference server! The full boot chain is working."
MODEL_ID = "mock-model"

APPROVAL_COMMAND_TRIGGER = "E2E_APPROVAL_COMMAND_TRIGGER"
BLOCKING_CLARIFY_TRIGGER = "E2E_BLOCKING_CLARIFY_TRIGGER"
PROVIDER_FAILURE_TRIGGER = "E2E_PROVIDER_FAILURE_TRIGGER"
SLOW_STREAM_TRIGGER = "E2E_SLOW_STREAM_TRIGGER"
MARKDOWN_TRIGGER = "E2E_MARKDOWN_TRIGGER"

APPROVAL_COMMAND = "rm -rf /tmp/hermes-e2e-approval-probe"
APPROVAL_DONE_REPLY = "Approved command finished. The approval flow is working."
BLOCKING_CLARIFY_QUESTION = "Should the mock keep working?"
CLARIFY_DONE_REPLY = "Clarify answered. The clarify flow is working."
PROVIDER_FAILURE_MESSAGE = "Incorrect API key provided: e2e-mock-key (mock provider failure)."
SLOW_WORDS = 60
SLOW_REPLY = " ".join(f"slow-{i:02d}" for i in range(1, SLOW_WORDS + 1))
MARKDOWN_REPLY = """# Mock report

Here is a **markdown-rich** reply with `inline code` and a [link](https://example.com).

## Steps

- First bullet item
- Second bullet item with *emphasis*
- Third bullet item

1. Numbered one
2. Numbered two

```python
def greet(name: str) -> str:
    return f"hello, {name}"
```

> A short block quote closes the reply.
"""


def message_text(message: dict | None) -> str:
    """Flatten an OpenAI message's content (string or content-part list) to text."""
    content = (message or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def plan(messages: list) -> dict:
    """Pure reply selection: ``{"status", "text", "tool_calls", "interval"}``."""
    last_user = max((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "user"), default=-1)
    text = message_text(messages[last_user]) if last_user >= 0 else ""
    answered = any(isinstance(m, dict) and m.get("role") == "tool" for m in messages[last_user + 1:])
    reply = {"status": 200, "text": DEFAULT_REPLY, "tool_calls": [], "slow": False}
    if PROVIDER_FAILURE_TRIGGER in text:
        reply.update(status=401, text=PROVIDER_FAILURE_MESSAGE)
    elif APPROVAL_COMMAND_TRIGGER in text:
        if answered:
            reply.update(text=APPROVAL_DONE_REPLY)
        else:
            reply.update(text="", tool_calls=[("terminal", {"command": APPROVAL_COMMAND})])
    elif BLOCKING_CLARIFY_TRIGGER in text:
        if answered:
            reply.update(text=CLARIFY_DONE_REPLY)
        else:
            questions = [{"question": BLOCKING_CLARIFY_QUESTION, "choices": ["Yes", "No"]}]
            reply.update(text="", tool_calls=[("clarify", {"questions": questions})])
    elif SLOW_STREAM_TRIGGER in text:
        reply.update(text=SLOW_REPLY, slow=True)
    elif MARKDOWN_TRIGGER in text:
        reply.update(text=MARKDOWN_REPLY)
    return reply


def wire_tool_calls(calls: list, turn: int, streaming: bool) -> list:
    out = []
    for index, (name, args) in enumerate(calls):
        call = {"id": f"call_e2e_{turn}_{index}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}
        if streaming:
            call = {"index": index, **call}
        out.append(call)
    return out


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def mock(self) -> MockServer:
        return cast(MockServer, self.server)

    def log_message(self, format, *args):  # quiet by default; --verbose logs to stderr
        if self.mock.verbose:
            sys.stderr.write("[mock-llm] " + format % args + "\n")

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/v1/models":
            self._json(200, {"object": "list", "data": [
                {"id": model, "object": "model", "created": 0, "owned_by": "mock"}
                for model in self.mock.models]})
        elif path == "/__mock/requests":
            with self.mock.lock:
                self._json(200, {"requests": list(self.mock.requests)})
        else:
            self._json(404, {"error": {"message": f"mock: no route {path}", "type": "not_found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not self.path.startswith("/v1/chat/completions"):
            self._json(404, {"error": {"message": f"mock: no route {self.path}", "type": "not_found"}})
            return
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        listed = body.get("messages")
        messages = listed if isinstance(listed, list) else []
        model = body.get("model") or MODEL_ID
        streaming = body.get("stream") is True
        reply = plan(messages)
        users = [message_text(m) for m in messages if isinstance(m, dict) and m.get("role") == "user"]
        with self.mock.lock:
            self.mock.turn += 1
            turn = self.mock.turn
            self.mock.requests.append({
                "turn": turn, "model": model, "stream": streaming,
                "prompt": users[-1] if users else None,
                "tools": sorted(t.get("function", {}).get("name", "") for t in body.get("tools") or []
                                if isinstance(t, dict)),
                "tool_results": [message_text(m) for m in messages
                                 if isinstance(m, dict) and m.get("role") == "tool"],
                "status": reply["status"],
            })
        if reply["status"] != 200:
            self._json(reply["status"], {"error": {
                "code": "invalid_api_key", "message": reply["text"], "type": "invalid_request_error"}})
            return
        finish = "tool_calls" if reply["tool_calls"] else "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}
        if not streaming:
            message = {"role": "assistant", "content": reply["text"] or None}
            if reply["tool_calls"]:
                message["tool_calls"] = wire_tool_calls(reply["tool_calls"], turn, False)
            self._json(200, {"id": "mock-completion", "object": "chat.completion", "created": 0, "model": model,
                             "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                             "usage": usage})
            return
        self._stream(model, reply, finish, usage, turn)

    def _stream(self, model: str, reply: dict, finish: str, usage: dict, turn: int) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def chunk(delta: dict, finish_reason=None, **extra) -> None:
            payload = {"id": "mock-completion", "object": "chat.completion.chunk", "created": 0, "model": model,
                       "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}], **extra}
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()

        interval = self.mock.slow_interval if reply["slow"] else self.mock.word_interval
        try:
            chunk({"role": "assistant", "content": ""})
            # Split keeping whitespace attached so newlines in markdown survive verbatim.
            pieces = [p for p in _pieces(reply["text"])]
            for piece in pieces:
                chunk({"content": piece})
                if interval:
                    time.sleep(interval)
            if reply["tool_calls"]:
                chunk({"tool_calls": wire_tool_calls(reply["tool_calls"], turn, True)})
            chunk({}, finish, usage=usage)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # The gateway hung up mid-stream: that is the interrupt path working.
            with self.mock.lock:
                self.mock.requests[-1 if self.mock.requests[-1]["turn"] == turn else 0]["aborted"] = True


def _pieces(text: str) -> list:
    """Word-sized stream chunks that concatenate back to ``text`` exactly."""
    out, current = [], ""
    for char in text:
        if char in " \n" and current and current[-1] not in " \n":
            out.append(current)
            current = ""
        current += char
    if current:
        out.append(current)
    return out


class MockServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int = 0, *, slow_interval: float = 0.25, word_interval: float = 0.0,
                 verbose: bool = False, models: tuple = (MODEL_ID, "mock-model-2")):
        super().__init__(("127.0.0.1", port), MockHandler)
        self.slow_interval = slow_interval
        self.word_interval = word_interval
        self.verbose = verbose
        self.models = models
        self.lock = threading.Lock()
        self.requests: list = []
        self.turn = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/v1"

    def start(self) -> MockServer:
        # health: allow HX012 -- stdlib-only test server outside Hermes: no profile scope exists to carry
        threading.Thread(target=self.serve_forever, name="mock-llm", daemon=True).start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--port", type=int, default=0, help="0 picks a free port")
    parser.add_argument("--slow-interval", type=float, default=0.25, help="seconds per word for the slow trigger")
    parser.add_argument("--word-interval", type=float, default=0.0, help="seconds per word for every other reply")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    server = MockServer(args.port, slow_interval=args.slow_interval, word_interval=args.word_interval,
                        verbose=args.verbose)
    print(json.dumps({"port": server.server_port, "url": server.url}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
