"""Stream and verify release objects through the signed R2 transport."""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
import hashlib
import json
from pathlib import Path
import hmac
import http.client
import io
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone, UTC
from typing import Callable, Iterable, Iterator, cast
from urllib.parse import quote, urlparse

from scripts.releases.r2_scope import R2Scope

REGION = "auto"
SERVICE = "s3"
EMPTY_SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

_CONTENT_TYPES_PATH = Path(__file__).resolve().parents[1] / "release-content-types.json"
with _CONTENT_TYPES_PATH.open(encoding="utf-8") as _file:
    _CONTENT_TYPES = tuple(json.load(_file).items())

def content_type_for(filename: str) -> str | None:
    lower = filename.lower()
    base = lower[lower.rfind("/") + 1:]
    for key, mime in _CONTENT_TYPES:
        if "." in key:
            if lower.endswith(key):
                return mime
        elif base == key:
            return mime
    return None


# ---------------------------------------------------------------------------
# SigV4 (pure; tests pin these against botocore-generated vectors)
# ---------------------------------------------------------------------------

_UNRESERVED = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~"
)


def rfc3986_encode(value: str) -> str:
    """RFC3986 encode: everything except unreserved [A-Za-z0-9-_.~]."""
    out: list[str] = []
    for char in value:
        if char in _UNRESERVED:
            out.append(char)
        else:
            out.extend(f"%{b:02X}" for b in char.encode("utf-8"))
    return "".join(out)


def canonical_query(params: dict[str, str]) -> str:
    """Canonical query string: params sorted by encoded key (then value)."""
    pairs = sorted(
        (rfc3986_encode(k), rfc3986_encode(str(v))) for k, v in params.items()
    )
    return "&".join(f"{k}={v}" for k, v in pairs)


def _header_value(headers: dict[str, str], name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name:
            return str(value)
    raise KeyError(name)


def canonical_request(
    method: str,
    path: str,
    query: str,
    headers: dict[str, str],
    payload_hash: str,
) -> str:
    """Canonical request for one S3-style request. Header names are
    canonicalized lowercase + sorted; values are read case-insensitively
    (the mixed-case 'Content-Type' regression is pinned by a test)."""
    names = sorted(k.lower() for k in headers)
    whitespace = re.compile(r"\s+")

    def _collapsed(name: str) -> str:
        return whitespace.sub(" ", _header_value(headers, name).strip())

    canonical_headers = "\n".join(f"{n}:{_collapsed(n)}" for n in names)
    return "\n".join(
        [method, path, query, canonical_headers, "", ";".join(names), payload_hash]
    )


def string_to_sign(canonical: str, date: str, scope: str) -> str:
    sts_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return "\n".join(["AWS4-HMAC-SHA256", date, scope, sts_hash])


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def signature(sts_text: str, secret_key: str, date: str, region: str, service: str) -> str:
    k_date = _hmac(f"AWS4{secret_key}".encode(), date)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    k_signing = _hmac(k_service, "aws4_request")
    return hmac.new(k_signing, sts_text.encode("utf-8"), hashlib.sha256).hexdigest()


def auth_header(
    *,
    method: str,
    host: str,
    path: str,
    query: str,
    headers: dict[str, str],
    payload_hash: str,
    access_key_id: str,
    secret_key: str,
    now: str,
    region: str = REGION,
    service: str = SERVICE,
) -> str:
    """Full AWS4-HMAC-SHA256 Authorization header value for one request."""
    date = now[:8]
    canonical = canonical_request(method, path, query, headers, payload_hash)
    sts = string_to_sign(canonical, now, f"{date}/{region}/{service}/aws4_request")
    sig = signature(sts, secret_key, date, region, service)
    signed_headers = ";".join(sorted(k.lower() for k in headers))
    return (
        f"AWS4-HMAC-SHA256 Credential={access_key_id}/{date}/{region}/{service}/aws4_request, "
        f"SignedHeaders={signed_headers}, Signature={sig}"
    )


# ---------------------------------------------------------------------------
# R2 request plumbing
# ---------------------------------------------------------------------------

def s3_endpoint(account_id: str) -> str:
    return f"https://{account_id}.r2.cloudflarestorage.com"


def encode_key_path(key: str) -> str:
    """Encode an object key into the URI path, segment by segment."""
    return "/".join(rfc3986_encode(seg) for seg in key.split("/"))


def amz_timestamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


class R2RequestError(Exception):
    def __init__(self, method: str, path: str, status: int, body: str = ""):
        self.method, self.path, self.status, self.body = method, path, status, body
        super().__init__(f"R2 {method} {path} -> {status}" + (f": {body[:300]}" if body else ""))


class Response:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes):
        self.status = status
        self.headers = {k.lower(): v for k, v in headers}
        self._body = body

    def text(self) -> str:
        return self._body.decode("utf-8", errors="replace")

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


def r2_headers(
    method: str,
    host: str,
    path: str,
    query: str,
    body_hash: str,
    now: str,
    creds: dict[str, str],
    content_type: str | None = None,
    content_length: int | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, str]:
    headers = {
        "host": host,
        "x-amz-date": now,
        "x-amz-content-sha256": body_hash,
    }
    # Content-Type / Content-Length / extras (Range, If-None-Match, ...)
    # join BEFORE signing so they land in SignedHeaders like everything else.
    if content_type:
        headers["Content-Type"] = content_type
    if content_length is not None:
        headers["Content-Length"] = str(content_length)
    if extra_headers:
        headers.update(extra_headers)
    headers["authorization"] = auth_header(
        method=method, host=host, path=path, query=query, headers=headers,
        payload_hash=body_hash, access_key_id=creds["access_key_id"],
        secret_key=creds["secret_key"], now=now,
    )
    return headers


def _connection(url: str, timeout: float) -> http.client.HTTPConnection:
    parsed = urlparse(url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if parsed.scheme == "https":
        import ssl
        conn = http.client.HTTPSConnection(
            parsed.hostname, port, context=ssl.create_default_context(), timeout=timeout
        )
    else:
        conn = http.client.HTTPConnection(parsed.hostname, port, timeout=timeout)
    if _ACTIVE_BUDGET.get() is not None or _ACTIVE_CANCELS.get():
        conn.response_class = _BudgetedResponse
    return conn


_RETRYABLE_STATUSES = {500, 502, 503, 504}
_DOWNLOAD_RETRYABLE_STATUSES = _RETRYABLE_STATUSES | {408, 429, 520, 521, 522, 523, 524}
_DOWNLOAD_SINGLE_READ_TIMEOUT = 60.0
_CANCEL_POLL_INTERVAL = 0.25


class _DownloadCancelled(Exception):
    """Internal signal telling sibling download workers to stop after a fatal error."""


@dataclass(frozen=True)
class _TimeBudget:
    deadline: float
    per_request_timeout: float


_ACTIVE_BUDGET: ContextVar[_TimeBudget | None] = ContextVar("_r2_time_budget", default=None)
_ACTIVE_CANCELS: ContextVar[tuple[threading.Event, ...]] = ContextVar("_r2_cancels", default=())


def _is_cancelled(*extra: threading.Event | None) -> bool:
    return any(event.is_set() for event in _ACTIVE_CANCELS.get()) or any(
        event is not None and event.is_set() for event in extra
    )


@contextlib.contextmanager
def time_budget(total_seconds: float, *, per_request_timeout: float | None = None) -> Iterator[None]:
    """Bound wall time across R2 calls and retries in this scope.

    Every socket wait while reading a response ends by the deadline, and the retries in
    ``signed_request``, the downloads and ``put_object`` skip a sleep the time left cannot cover
    (``copy_object``'s do not). Connecting (per address tried), the TLS handshake and each send
    keep the timeout the connection opened with, at most ``per_request_timeout`` and the time left
    then, so each of those steps can still run up to that long past the deadline."""
    if total_seconds <= 0:
        raise ValueError(f"total_seconds must be positive, got {total_seconds!r}")
    per_req = total_seconds if per_request_timeout is None else per_request_timeout
    if per_req <= 0:
        raise ValueError(f"per_request_timeout must be positive, got {per_req!r}")
    deadline = time.monotonic() + total_seconds
    existing = _ACTIVE_BUDGET.get()
    if existing is not None:
        deadline = min(existing.deadline, deadline)
        per_req = min(existing.per_request_timeout, per_req)
    token = _ACTIVE_BUDGET.set(_TimeBudget(deadline=deadline, per_request_timeout=per_req))
    try:
        yield
    finally:
        _ACTIVE_BUDGET.reset(token)


def _effective_timeout(default: float) -> float:
    budget = _ACTIVE_BUDGET.get()
    if budget is None:
        return default
    remaining = budget.deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("R2 request time budget exhausted")
    return min(default, budget.per_request_timeout, remaining)


def _budget_exhausted() -> bool:
    budget = _ACTIVE_BUDGET.get()
    return budget is not None and budget.deadline <= time.monotonic()


class _BudgetedSocketReader(io.RawIOBase):
    """Give every socket wait only the time the active budget has left and observe cancellation.

    A socket timeout bounds one wait, not one read: a peer that trickles header or body bytes keeps
    each wait short while a single ``readline()`` or ``read(n)`` runs past the deadline or ignores
    batch cancellation."""

    def __init__(self, sock, raw: io.RawIOBase) -> None:
        super().__init__()
        self._sock, self._raw, self._timeout = sock, raw, sock.gettimeout()

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int | None:
        if self.closed:
            raise ValueError("I/O operation on closed file")
        if not _ACTIVE_CANCELS.get():
            self._sock.settimeout(_effective_timeout(self._timeout))
            return self._raw.readinto(buffer)
        idle_deadline = None if self._timeout is None else time.monotonic() + self._timeout
        while True:
            if _is_cancelled():
                raise _DownloadCancelled()
            if idle_deadline is None:
                idle_remaining = _CANCEL_POLL_INTERVAL
            else:
                idle_remaining = idle_deadline - time.monotonic()
                if idle_remaining <= 0:
                    raise TimeoutError("timed out")
            self._sock.settimeout(min(_effective_timeout(idle_remaining), _CANCEL_POLL_INTERVAL))
            try:
                # Poll the socket directly: SocketIO poisons itself permanently after its first timeout.
                return self._sock.recv_into(buffer)
            except TimeoutError:
                if _is_cancelled():
                    raise _DownloadCancelled()
                budget = _ACTIVE_BUDGET.get()
                if budget is not None and budget.deadline <= time.monotonic():
                    raise TimeoutError("R2 request time budget exhausted") from None
                if idle_deadline is not None and idle_deadline <= time.monotonic():
                    raise
            except BlockingIOError:
                return None

    def close(self) -> None:
        self._raw.close()
        super().close()


class _BudgetedResponse(http.client.HTTPResponse):
    """Read the status line, headers and body under the active time budget."""

    def __init__(self, sock, *args, **kwargs) -> None:
        super().__init__(sock, *args, **kwargs)
        self.fp = io.BufferedReader(_BudgetedSocketReader(sock, self.fp.detach()))


def _wait_for_retry(delay: float, events: tuple[threading.Event, ...]) -> bool:
    if not events:
        time.sleep(delay)
        return True
    if len(events) == 1:
        return not events[0].wait(delay)
    deadline = time.monotonic() + delay
    while True:
        if any(event.is_set() for event in events):
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        events[0].wait(min(0.05, remaining))


def _retry_sleep(delay: float, *, cancel: threading.Event | None = None) -> bool:
    """Sleep before a retry unless cancelled or an active time budget would expire first."""
    events = tuple(event for event in (*_ACTIVE_CANCELS.get(), cancel) if event is not None)
    if any(event.is_set() for event in events):
        return False
    budget = _ACTIVE_BUDGET.get()
    if budget is not None:
        remaining = budget.deadline - time.monotonic()
        if remaining <= delay:
            return False
    return _wait_for_retry(delay, events)


def signed_request(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    body_iter_factory: Callable[[], Iterable[bytes]] | None = None,
    body_hash: str = EMPTY_SHA,
    content_length: int | None = None,
    creds: dict[str, str],
    now: str,
    content_type: str | None = None,
    extra_headers: dict[str, str] | None = None,
    tries: int = 3,
) -> Response:
    """Signed request with retries. Path payloads get a FRESH stream per
    attempt (a consumed iterator cannot be replayed). Raises R2RequestError
    on a final non-2xx response."""
    parsed = urlparse(url)
    query = parsed.query
    last: Response | None = None
    for attempt in range(1, tries + 1):
        timeout = _effective_timeout(600.0)
        body_iter = body_iter_factory() if body_iter_factory is not None else None
        headers = r2_headers(
            method, parsed.netloc, parsed.path, query, body_hash, now, creds,
            content_type=content_type, content_length=content_length,
            extra_headers=extra_headers,
        )
        conn = _connection(url, timeout=timeout)
        try:
            conn.request(
                method,
                parsed.path + ("?" + query if query else ""),
                body=body_iter if body_iter is not None else body,
                headers=headers,
            )
            res = conn.getresponse()
            data = res.read()
        except (OSError, http.client.HTTPException):
            if attempt == tries or not _retry_sleep(float(attempt)):
                raise
            continue
        finally:
            conn.close()
            if body_iter is not None and hasattr(body_iter, "close"):
                body_iter.close()
        response = Response(res.status, res.getheaders(), data)
        if 200 <= response.status < 300:
            return response
        last = response
        if response.status in _RETRYABLE_STATUSES and attempt < tries and _retry_sleep(1.0 * attempt):
            continue
        raise R2RequestError(method, parsed.path, response.status, response.text())
    raise R2RequestError(method, parsed.path, last.status if last else 0)


def stream_file(path: str, chunk_size: int = 1024 * 1024) -> Iterable[bytes]:
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            yield chunk


def file_sha256(path: str | bytes | os.PathLike[str]) -> str:
    if not _ACTIVE_CANCELS.get():
        with open(path, "rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(4 * 1024 * 1024):
            if _is_cancelled():
                raise _DownloadCancelled()
            digest.update(chunk)
    if _is_cancelled():
        raise _DownloadCancelled()
    return digest.hexdigest()


def verify_remote_artifact(
    url: str,
    creds: dict[str, str],
    now: str,
    expected_size: int,
    digest: str,
    algorithm: str = "sha512",
    encoding: str = "base64",
    fetcher: Callable[[str], Response] | None = None,
) -> None:
    """STREAMED GET (release artifacts are ~2GiB — never buffered whole);
    size + digest must both match or the artifact is corrupt."""
    if fetcher is not None:
        response = fetcher(url)
        if response.status >= 400:
            raise R2RequestError("GET", urlparse(url).path, response.status)
        data = response._body
        hash_obj = hashlib.new(algorithm)
        hash_obj.update(data)
        size = len(data)
    else:
        hash_obj, size = _stream_and_hash(url, creds, now, algorithm)
    actual = (
        __import__("base64").b64encode(hash_obj.digest()).decode("ascii")
        if encoding == "base64"
        else hash_obj.hexdigest()
    )
    if size != expected_size or actual != digest:
        raise ValueError(f"Artifact checksum mismatch: {urlparse(url).path}")


def download_object(
    creds: dict[str, str], base: str, bucket: str, key: str, file: Path, now: str,
    *, expected_size: int, expected_sha256: str, part_size: int | None = None, ranged: bool = False,
) -> None:
    url = R2Scope.configured().object_url(base, bucket, key)
    parsed = urlparse(url)

    def headers(attempt: int, range_header: str | None = None, *, fresh_timestamp: bool = False) -> dict[str, str]:
        stamp = amz_timestamp() if (fresh_timestamp or attempt > 1) else now
        extra = {"Range": range_header} if range_header is not None else None
        return r2_headers("GET", parsed.netloc, parsed.path, "", EMPTY_SHA, stamp, creds, extra_headers=extra)

    _download_url(url, file, headers, expected_size=expected_size, expected_sha256=expected_sha256,
                  part_size=part_size, ranged=ranged)


def public_artifact_url(base: str, key: str) -> str:
    """Public reads never carry credentials or follow redirects out of the archive."""
    parsed = urlparse(base)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.params
            or any(c in base for c in ('%', '\\')) or any(ord(c) <= 32 for c in base)
            or any(part in ('.', '..') for part in parsed.path.split('/'))
            or not (parsed.scheme == 'https' or (parsed.scheme == 'http'
                    and parsed.hostname in ('127.0.0.1', 'localhost', '::1')))):
        raise ValueError('Invalid public artifact base URL')
    return public_url_for(base, relative_artifact_path(key))


def read_public_receipt(base: str, key: str) -> dict:
    url = public_artifact_url(base, key)
    parsed = urlparse(url)
    conn = _connection(url, timeout=_effective_timeout(60.0))
    try:
        conn.request('GET', parsed.path)
        response = conn.getresponse()
        if response.status != 200:
            raise R2RequestError('GET', parsed.path, response.status)
        # Receipts are metadata, never an unbounded binary download.
        body = response.read(4 * 1024 * 1024 + 1)
        if len(body) > 4 * 1024 * 1024:
            raise ValueError('Public handoff receipt exceeds metadata limit')
        return json.loads(body)
    finally:
        conn.close()


class _TransferMismatch(ValueError):
    """A completed download whose size or SHA256 disagrees with its receipt."""


class _RangedPartTruncated(_TransferMismatch):
    """A ranged 206 part ended before delivering its full byte range."""


def download_public_object(
    base: str, key: str, file: Path, *, expected_size: int, expected_sha256: str,
    part_size: int | None = None, ranged: bool = False,
) -> None:
    def headers(_attempt: int, range_header: str | None = None, *, fresh_timestamp: bool = False) -> dict[str, str]:
        return {"Range": range_header} if range_header is not None else {}

    _download_url(public_artifact_url(base, key), file, headers,
                  expected_size=expected_size, expected_sha256=expected_sha256,
                  part_size=part_size, ranged=ranged)


def _download_url(
    url: str, file: Path, request_headers: Callable[..., dict[str, str]],
    *, expected_size: int, expected_sha256: str, part_size: int | None = None, ranged: bool = False,
) -> None:
    """Publish a download locally only after its exact receipt matches."""
    from scripts.releases.progress import log
    from . import r2_multipart

    if type(expected_size) is not int or expected_size < 0 or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256):
        raise ValueError("Invalid artifact size or SHA256")
    effective_part_size = r2_multipart.DOWNLOAD_PART_SIZE if part_size is None else part_size
    if effective_part_size <= 0:
        raise ValueError("Download part_size must be positive")
    file = Path(file)
    file.parent.mkdir(parents=True, exist_ok=True)
    fallback_fresh_timestamp = False
    if ranged and expected_size > effective_part_size:
        try:
            if r2_multipart.download_file(
                url, file, request_headers,
                expected_size=expected_size, expected_sha256=expected_sha256, part_size=effective_part_size,
            ):
                return
        except (TimeoutError, _RangedPartTruncated) as error:
            if _is_cancelled():
                raise _DownloadCancelled() from error
            if _budget_exhausted():
                raise
            reason = "timed out" if isinstance(error, TimeoutError) else "truncated"
            log(
                f"  ! {urlparse(url).path} parallel ranged download {reason} "
                f"({type(error).__name__}: {error}); falling back to single-stream GET"
            )
        fallback_fresh_timestamp = True
    _download_single(
        url, file, request_headers,
        expected_size=expected_size, expected_sha256=expected_sha256,
        fresh_timestamp=fallback_fresh_timestamp,
    )


def _download_single(
    url: str, file: Path, request_headers: Callable[..., dict[str, str]],
    *, expected_size: int, expected_sha256: str, fresh_timestamp: bool = False,
) -> None:
    import tempfile
    from scripts.releases.progress import log

    parsed = urlparse(url)
    for attempt in range(1, 4):
        if _is_cancelled():
            raise _DownloadCancelled()
        conn = _connection(url, timeout=_effective_timeout(_DOWNLOAD_SINGLE_READ_TIMEOUT))
        response: http.client.HTTPResponse | None = None
        temporary = None
        retryable_error: BaseException | None = None
        try:
            headers = (
                request_headers(attempt, fresh_timestamp=True)
                if fresh_timestamp
                else request_headers(attempt)
            )
            conn.request("GET", parsed.path, headers=headers)
            response = conn.getresponse()
            if response.status != 200:
                raise R2RequestError("GET", parsed.path, response.status)
            digest, size = hashlib.sha256(), 0
            with tempfile.NamedTemporaryFile(dir=file.parent, prefix=f".{file.name}.", delete=False) as output:
                temporary = Path(output.name)
                while chunk := response.read(1024 * 1024):
                    if _is_cancelled():
                        raise _DownloadCancelled()
                    digest.update(chunk)
                    size += len(chunk)
                    if size > expected_size:
                        raise _TransferMismatch(f"Artifact checksum mismatch: {parsed.path}")
                    output.write(chunk)
            if _is_cancelled():
                raise _DownloadCancelled()
            if size != expected_size or digest.hexdigest() != expected_sha256:
                raise _TransferMismatch(f"Artifact checksum mismatch: {parsed.path}")
            temporary.replace(file)
            temporary = None
            return
        except _DownloadCancelled:
            raise
        except _TransferMismatch as error:
            # The receipt is the authority: a body that disagrees with it is a bad transfer, so
            # fetch again; a stored object that really differs fails the same way three times.
            retryable_error = error
        except R2RequestError as error:
            if error.status not in _DOWNLOAD_RETRYABLE_STATUSES:
                raise
            retryable_error = error
        except (OSError, http.client.HTTPException) as error:
            retryable_error = error
        finally:
            if response is not None:
                response.close()
            conn.close()
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        if _is_cancelled():
            raise _DownloadCancelled()
        if attempt == 3:
            raise retryable_error
        delay = float(2 ** (attempt - 1))
        log(
            f"  ! {parsed.path} attempt {attempt}/3 failed "
            f"({type(retryable_error).__name__}: {retryable_error}); retrying in {delay:.0f}s"
        )
        if not _retry_sleep(delay):
            if _is_cancelled():
                raise _DownloadCancelled()
            raise retryable_error


def _stream_and_hash(url: str, creds: dict[str, str], now: str, algorithm: str):
    """True streaming GET: hash + count bytes as chunks arrive off the
    socket, never materializing the body in memory."""
    parsed = urlparse(url)
    headers = r2_headers(
        "GET", parsed.netloc, parsed.path, parsed.query, EMPTY_SHA, now, creds
    )
    conn = _connection(url, timeout=_effective_timeout(600.0))
    hash_obj = hashlib.new(algorithm)
    size = 0
    try:
        conn.request("GET", parsed.path + ("?" + parsed.query if parsed.query else ""), headers=headers)
        res = conn.getresponse()
        if res.status >= 400:
            raise R2RequestError("GET", parsed.path, res.status)
        while chunk := res.read(1024 * 1024):
            hash_obj.update(chunk)
            size += len(chunk)
    finally:
        conn.close()
    return hash_obj, size


# ---------------------------------------------------------------------------
# Layout helpers (pure)
# ---------------------------------------------------------------------------

def channel_for_tag(tag: str) -> str:
    """Return the release channel encoded by a canonical tag.

    A commit build publishes to no channel; asking for its channel is a bug, never ``stable``."""
    from hermes_cli.update_channel import is_canary_tag, is_commit_tag

    if is_commit_tag(tag):
        raise ValueError(f"Commit builds publish to no release channel: {tag!r}")
    return "canary" if is_canary_tag(tag) else "stable"


def staging_key_for(tag: str, filename: str) -> str:
    return f"releases/tag/{tag}/{filename}"


_WIN_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"COM{i}" for i in range(1, 10)] + ["COM¹", "COM²", "COM³"]
    + [f"LPT{i}" for i in range(1, 10)] + ["LPT¹", "LPT²", "LPT³"]
)


def _is_windows_reserved(value: str) -> bool:
    """True if any path component is reserved on Windows.

    Port of ntpath.isreserved() (added in Python 3.13; release CI may run
    older system Pythons, so inline the semantics rather than depend on it).
    """
    for part in reversed(value.split("/")):
        # Trailing dots and spaces are reserved.
        if part[-1:] in (".", " ") and part not in (".", ".."):
            return True
        stem = part.partition(".")[0].rstrip(" ").upper()
        if stem in _WIN_RESERVED_NAMES:
            return True
    return False


def relative_artifact_path(value: str) -> str:
    """Validate the original path before any filesystem normalization."""
    if (not isinstance(value, str) or not value or value.startswith("/")
            or any(part in ("", ".", "..") for part in value.split("/"))
            or any(c in value for c in "\\:%?#") or any(ord(c) < 32 for c in value)
            or _is_windows_reserved(value)):
        raise ValueError("Invalid release artifact path")
    return value


# Public download origin for object keys. CI supplies the authoritative
# value as CLOUDFLARE_R2_PUBLIC_URL; the documented production origin is the
# fallback so a local command can still name a page it is about to publish.
DEFAULT_PUBLIC_URL = "https://hermes-assets.nousresearch.com"


def public_base_url(explicit: str | None = None) -> str:
    return R2Scope.configured().public_base(
        explicit or os.environ.get("CLOUDFLARE_R2_PUBLIC_URL") or DEFAULT_PUBLIC_URL
    )


def public_url_for(base_url: str, key: str) -> str:
    """Public download URL of an object key (segment-wise encoded)."""
    return f"{base_url.rstrip('/')}/{quote(key, safe='/')}"


def cache_control_for(key: str) -> str | None:
    """APT indexes are mutable; by-hash indexes and versioned packages are not."""
    if key.startswith("ci-cache/"):
        return "private, no-store"
    if key.startswith("releases/channels/"):
        return "no-store"
    if key.startswith(("releases/channel-builds/", "releases/channel-identities/")):
        return "public, max-age=31536000, immutable"
    if key.endswith(".html") or key.startswith("releases/stable/"):
        return "no-store"
    if not key.startswith("releases/termux/"):
        return None
    return (
        "public, max-age=31536000, immutable"
        if "/by-hash/" in key or "/pool/" in key
        else "no-store"
    )


# ---------------------------------------------------------------------------
# Credentials / env
# ---------------------------------------------------------------------------

def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        print(
            f"::error::missing env {name} — see the header comment in scripts/releases/r2.py",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return value


def credentials() -> tuple[dict[str, str], str, str]:
    """(creds, base, bucket) from the R2 env vars. No secrets are printed."""
    R2Scope.configured()  # Fail closed on a malformed disposable lease.
    creds = {
        "access_key_id": required_env("CLOUDFLARE_R2_ACCESS_KEY_ID"),
        "secret_key": required_env("CLOUDFLARE_R2_SECRET_ACCESS_KEY"),
    }
    base = s3_endpoint(required_env("CLOUDFLARE_R2_ACCOUNT_ID"))
    bucket = required_env("CLOUDFLARE_R2_BUCKET")
    return creds, base, bucket


# ---------------------------------------------------------------------------
# put
# ---------------------------------------------------------------------------

def put_object(
    creds: dict[str, str],
    base: str,
    bucket: str,
    key: str,
    payload: str | bytes,
    now: str,
    content_type: str | None,
    conditions: dict[str, str] | None = None,
    fetcher: Callable[..., Response] | None = None,
    *,
    multipart_part_size: int = 64 * 1024 * 1024,
) -> None:
    """Stream file paths, using multipart for large artifacts, or send bytes.

    Immutable conflicts must match the local digest before reuse.
    """
    conditions = conditions or {}
    is_path = isinstance(payload, (str, os.PathLike))
    if is_path:
        payload = os.fspath(payload)
        size = os.path.getsize(payload)
        body_hash = file_sha256(payload)

        def body_iter_factory() -> Iterable[bytes]:
            return stream_file(payload)

        body: bytes | None = None
    else:
        size = len(payload)
        body_hash = hashlib.sha256(payload).hexdigest()
        body_iter_factory = None
        body = payload

    cache_control = cache_control_for(key)
    extra = dict(conditions)
    if cache_control:
        extra["Cache-Control"] = cache_control

    url = R2Scope.configured().object_url(base, bucket, key)
    last_error: Exception | None = None
    response: Response | None = None
    for _ in range(3):
        try:
            if is_path and size > multipart_part_size:
                from .r2_multipart import upload_file

                upload_file(url, cast(str, payload), size, creds, content_type, extra, multipart_part_size)
                break
            response = (
                fetcher(method="PUT", url=url, body_hash=body_hash, body=body,
                        content_length=size, extra_headers=extra)
                if fetcher is not None
                else signed_request(
                    "PUT", url, body=body, body_iter_factory=body_iter_factory,
                    body_hash=body_hash, content_length=size, creds=creds, now=now,
                    content_type=content_type, extra_headers=extra,
                )
            )
            break
        except R2RequestError as err:
            last_error = err
            if err.status == 412 and is_path and conditions.get("If-None-Match") == "*":
                # Immutable conflict: verify the remote bytes ARE ours.
                verify_remote_artifact(
                    url, creds, now, size, body_hash, algorithm="sha256", encoding="hex",
                    fetcher=fetcher,
                )
                response = None
                break
            if err.status in _RETRYABLE_STATUSES and _retry_sleep(1.0):
                continue
            raise
    else:
        raise last_error if last_error else R2RequestError("PUT", key, 0)
    if response is not None and response.status >= 400:
        raise R2RequestError("PUT", key, response.status, response.text())

    # HEAD verifies the upload landed at the right size; fall back to a
    # 1-byte ranged GET (Content-Range carries the authoritative total).
    head = (
        fetcher(method="HEAD", url=url, body_hash=EMPTY_SHA)
        if fetcher is not None
        else signed_request("HEAD", url, creds=creds, now=now)
    )
    remote_size = head.header("content-length")
    if remote_size is None:
        ranged = (
            fetcher(method="GET", url=url, body_hash=EMPTY_SHA,
                    extra_headers={"Range": "bytes=0-0"})
            if fetcher is not None
            else signed_request("GET", url, creds=creds, now=now,
                                extra_headers={"Range": "bytes=0-0"})
        )
        content_range = ranged.header("content-range") or ""
        match = re.search(r"bytes 0-0/(\d+)", content_range)
        if not match:
            raise R2RequestError(
                "GET", key, ranged.status,
                f"could not determine remote size (content-range: {content_range!r})",
            )
        remote_size = match.group(1)
    if str(remote_size) != str(size):
        raise R2RequestError("HEAD", key, head.status, f"size mismatch (remote {remote_size}, local {size})")
    from scripts.releases.upload_summary import note
    note(key)
    print(f"OK r2: {key} ({size} bytes)")


MAX_SINGLE_COPY_SIZE = 5 * 1024**3
_RETRYABLE_COPY_CODES = frozenset({"InternalError", "SlowDown", "ServiceUnavailable", "RequestTimeout"})


def head_object(
    creds: dict[str, str],
    base: str,
    bucket: str,
    key: str,
    now: str,
    fetcher: Callable[..., Response] | None = None,
) -> Response | None:
    """HEAD one object, or None when it does not exist."""
    url = R2Scope.configured().object_url(base, bucket, key)
    if fetcher is not None:
        response = fetcher(method="HEAD", url=url, body_hash=EMPTY_SHA)
        if response.status == 404:
            return None
        if response.status >= 400:
            raise R2RequestError("HEAD", key, response.status, response.text())
        return response
    try:
        return signed_request("HEAD", url, creds=creds, now=now)
    except R2RequestError as err:
        if err.status == 404:
            return None
        raise


def _parse_copy_result(dest_key: str, response: Response) -> None:
    from xml.etree import ElementTree as ET

    text = response.text().strip()
    if not text:
        raise R2RequestError("PUT", dest_key, 502, "Empty CopyObject response")
    try:
        root = ET.fromstring(text)  # noqa: S314 -- release tooling runs on CI's stdlib-only Python; parses our own R2 bucket's API response
    except ET.ParseError as exc:
        raise R2RequestError("PUT", dest_key, 502, text) from exc
    if root.tag.rsplit("}", 1)[-1] == "CopyObjectResult":
        return
    code = root.findtext("{*}Code") or ""
    status = 503 if code in _RETRYABLE_COPY_CODES else 400
    raise R2RequestError("PUT", dest_key, status, text)


def _verify_copied_destination(
    creds: dict[str, str],
    base: str,
    bucket: str,
    dest_key: str,
    expected_size: int,
    meta_headers: dict[str, str],
    fetcher: Callable[..., Response] | None,
) -> None:
    dest_head = head_object(creds, base, bucket, dest_key, amz_timestamp(), fetcher=fetcher)
    if dest_head is None or dest_head.header("content-length") != str(expected_size):
        remote = dest_head.header("content-length") if dest_head is not None else None
        status = 502 if dest_head is None else dest_head.status
        raise R2RequestError("HEAD", dest_key, status, f"size mismatch (remote {remote}, expected {expected_size})")
    for header_name, expected_val in meta_headers.items():
        if dest_head.header(header_name) != expected_val:
            raise ValueError(f"Copied object metadata mismatch for {header_name}: {dest_key}")


@dataclass(frozen=True)
class CopySource:
    """A CopyObject source checked against its receipt size and the single-copy limit. The copy
    is conditional on this ETag, so it fails if the object changed after the check."""

    key: str
    size: int
    etag: str


def copy_source(
    creds: dict[str, str],
    base: str,
    bucket: str,
    key: str,
    now: str,
    *,
    expected_size: int,
    fetcher: Callable[..., Response] | None = None,
) -> CopySource:
    """Check a CopyObject source before anything is written: its path, the single-copy limit, and
    that the object exists at its receipt size with an ETag to bind the copy to."""
    relative_artifact_path(key)
    if type(expected_size) is not int or expected_size <= 0 or expected_size > MAX_SINGLE_COPY_SIZE:
        raise ValueError(f"CopyObject size must be between 1 and {MAX_SINGLE_COPY_SIZE} bytes")
    head = head_object(creds, base, bucket, key, now, fetcher=fetcher)
    if head is None:
        raise R2RequestError("HEAD", key, 404)
    if head.header("content-length") != str(expected_size):
        raise ValueError(f"Source artifact size mismatch: {key}")
    etag = head.header("etag")
    if not etag:
        raise R2RequestError("HEAD", key, 502, "missing ETag: the copy could not be bound to this object")
    return CopySource(key=key, size=expected_size, etag=etag)


def copy_object(
    creds: dict[str, str],
    base: str,
    bucket: str,
    source: CopySource,
    dest_key: str,
    now: str,
    *,
    content_type: str | None = None,
    content_disposition: str | None = None,
    metadata: dict[str, str] | None = None,
    fetcher: Callable[..., Response] | None = None,
) -> None:
    """Server-side S3/R2 CopyObject of a checked source, with explicit metadata replacement and
    HEAD verification."""
    relative_artifact_path(dest_key)
    scope = R2Scope.configured()
    dest_url = scope.object_url(base, bucket, dest_key)
    # R2's S3 CopyObject requires a leading slash on x-amz-copy-source.
    extra: dict[str, str] = {
        "x-amz-copy-source": f"/{bucket}/{encode_key_path(scope.key(source.key))}",
        "x-amz-copy-source-if-match": source.etag,
        "x-amz-metadata-directive": "REPLACE",
    }
    cache_control = cache_control_for(dest_key)
    if cache_control:
        extra["Cache-Control"] = cache_control
    if content_disposition:
        extra["Content-Disposition"] = content_disposition
    meta_headers = {f"x-amz-meta-{k.lower()}": str(v) for k, v in (metadata or {}).items()}
    extra.update(meta_headers)
    resolved_type = content_type if content_type is not None else content_type_for(dest_key)
    # One budget for HTTP errors, error documents sent with HTTP 200 and dropped connections:
    # signed_request gets tries=1, as multipart completion does, so 503s cannot multiply.
    for attempt in range(3):
        req_now = now if attempt == 0 else amz_timestamp()
        try:
            response = (
                fetcher(
                    method="PUT", url=dest_url, body_hash=EMPTY_SHA, body=None,
                    content_length=0, content_type=resolved_type, extra_headers=extra,
                )
                if fetcher is not None
                else signed_request(
                    "PUT", dest_url, body=None, body_hash=EMPTY_SHA, content_length=0,
                    creds=creds, now=req_now, content_type=resolved_type, extra_headers=extra, tries=1,
                )
            )
            if response.status >= 400:
                raise R2RequestError("PUT", dest_key, response.status, response.text())
            _parse_copy_result(dest_key, response)
            break
        except (R2RequestError, OSError, http.client.HTTPException) as err:
            retryable = not isinstance(err, R2RequestError) or err.status in _RETRYABLE_STATUSES
            if retryable and attempt < 2:
                time.sleep(float(attempt + 1))
                continue
            raise
    _verify_copied_destination(creds, base, bucket, dest_key, source.size, meta_headers, fetcher)
    from scripts.releases.upload_summary import note
    note(dest_key)
    print(f"OK r2: copied {source.key} -> {dest_key} ({source.size} bytes)")


def put(
    tag: str,
    key: str,
    file: str,
    key_is_full: bool = False,
    immutable: bool = False,
) -> None:
    """Upload one artifact. `key` is a filename archived under
    releases/tag/<tag>/ unless `key_is_full`. `immutable=True` sends
    If-None-Match: * to reject replacement of existing bytes."""
    creds, base, bucket = credentials()
    now = amz_timestamp()
    key_path = key if key_is_full else staging_key_for(tag, key)
    conditions = {"If-None-Match": "*"} if immutable else {}
    put_object(creds, base, bucket, key_path, file, now, content_type_for(key), conditions)


# ---------------------------------------------------------------------------
# list + prune helpers (pure)
# ---------------------------------------------------------------------------

def parse_list_xml(xml: str) -> dict:
    """Parse a ListObjectsV2 XML body into keys/lastModified/truncated/nextToken."""
    import html

    keys = re.findall(r"<Key>([^<]+)</Key>", xml)
    keys = [html.unescape(k) for k in keys]
    last_modified: dict[str, int] = {}
    truncated = "<IsTruncated>true</IsTruncated>" in xml
    token_match = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", xml)

    def _parse_epoch(text: str) -> int:
        # R2 emits both '...Z' and fractional '...mmmZ' forms; accept either.
        text = text.strip()
        if "." in text:
            return int(
                datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ")
                .replace(tzinfo=UTC)
                .timestamp()
            )
        return int(
            datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
            .replace(tzinfo=UTC)
            .timestamp()
        )

    for block in re.findall(r"<Contents>([\s\S]*?)</Contents>", xml):
        key_match = re.search(r"<Key>([^<]+)</Key>", block)
        lm_match = re.search(r"<LastModified>([^<]+)</LastModified>", block)
        if key_match and lm_match:
            last_modified[html.unescape(key_match.group(1))] = _parse_epoch(lm_match.group(1))
    return {
        "keys": keys,
        "lastModified": last_modified,
        "truncated": truncated,
        "nextToken": html.unescape(token_match.group(1)) if token_match else None,
    }


def list_objects(
    prefix: str = "",
    creds: dict[str, str] | None = None,
    base: str | None = None,
    bucket: str | None = None,
    fetcher: Callable[..., Response] | None = None,
) -> dict:
    if creds is None:
        creds, base, bucket = credentials()
    assert creds is not None and base is not None and bucket is not None
    scope = R2Scope.configured()
    prefix = scope.listing_prefix(prefix)
    keys: list[str] = []
    last_modified: dict[str, int] = {}
    token: str | None = None
    while True:
        params: dict[str, str] = {"list-type": "2", "max-keys": "1000"}
        if prefix:
            params["prefix"] = prefix
        if token:
            params["continuation-token"] = token
        query = canonical_query(params)
        url = f"{scope.bucket_url(base, bucket)}?{query}"
        if fetcher is not None:
            response = fetcher(method="GET", url=url, body_hash=EMPTY_SHA)
            if response.status >= 400:
                raise R2RequestError("GET", f"/{bucket}", response.status)
        else:
            response = signed_request("GET", url, creds=creds, now=amz_timestamp())
        parsed = parse_list_xml(response.text())
        keys.extend(parsed["keys"])
        last_modified.update(parsed["lastModified"])
        if not parsed["truncated"] or not parsed["nextToken"]:
            break
        token = parsed["nextToken"]
    return {"keys": [scope.logical_key(key) for key in keys],
            "lastModified": {scope.logical_key(key): value for key, value in last_modified.items()}}


def get_object(
    creds: dict[str, str], base: str, bucket: str, key: str, now: str,
    fetcher: Callable[..., Response] | None = None,
) -> str | None:
    """GET one object's body, or None when it does not exist / cannot be read."""
    url = R2Scope.configured().object_url(base, bucket, key)
    response = (
        fetcher(method="GET", url=url, body_hash=EMPTY_SHA)
        if fetcher is not None
        else signed_request("GET", url, creds=creds, now=now)
    )
    return response.text() if response.status < 400 else None


# Canary archives named by either tag shape: the current ``canary.<stamp>-vX.Y.Z`` and the retired
# ``vX.Y.Z+canary.<stamp>``, whose archives age out through the same window.
# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

USAGE = """usage:
  python -m scripts.releases.r2 put --tag vX.Y.Z --key <filename> --file <path> [--key-is-full] [--immutable]
  python -m scripts.releases.r2 list [--prefix <p>]

  --key-is-full: the --key is a FULL object key (e.g. releases/win32/stable/...),
                 not a filename to archive under releases/tag/<tag>/.
  --immutable:   send If-None-Match: * (refuse to overwrite an existing object).
"""

_VALUE_FLAGS = {"--tag", "--key", "--file", "--prefix"}
_BOOL_FLAGS = {"--key-is-full", "--immutable"}


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(USAGE, file=sys.stderr)
        raise SystemExit(2)
    cmd, rest = argv[0], argv[1:]
    args: dict[str, str | bool] = {}
    i = 0
    while i < len(rest):
        flag = rest[i]
        if flag in _VALUE_FLAGS:
            i += 1
            if i >= len(rest):
                print(USAGE, file=sys.stderr)
                raise SystemExit(2)
            args[flag[2:]] = rest[i]
        elif flag in _BOOL_FLAGS:
            args[flag[2:]] = True
        else:
            print(USAGE, file=sys.stderr)
            raise SystemExit(2)
        i += 1

    if cmd == "put":
        tag = args.get("tag") or os.environ.get("HERMES_PAYLOAD_TAG")
        key, file = args.get("key"), args.get("file")
        if not tag or not key or not file:
            print(USAGE, file=sys.stderr)
            raise SystemExit(2)
        put(
            tag=tag,
            key=key,
            file=file,
            key_is_full=bool(args.get("key-is-full")),
            immutable=bool(args.get("immutable")),
        )
    elif cmd == "list":
        listing = list_objects(prefix=str(args.get("prefix") or ""))
        for key in listing["keys"]:
            print(key)
    else:
        print(USAGE, file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    # Siblings import the canonical module; run the CLI on that same identity.
    from scripts.releases.r2 import main as cli_main

    try:
        cli_main()
    except SystemExit:
        raise
    except Exception as err:  # pragma: no cover — CLI error surface
        print(f"::error::{err}", file=sys.stderr)
        raise SystemExit(1)
