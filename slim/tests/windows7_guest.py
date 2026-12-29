"""Run the Slim compatibility checks in an approved QEMU guest.

The standalone qcow2 base must boot on BIOS/IDE and provide Windows 7 SP1 x64,
64-bit PowerShell 5.1, and the QEMU guest agent on its standard virtio port.
The base is hash-checked and writes go to a disposable overlay. The run has
no virtual network and uses a read-only ISO for the exact test inputs.
"""

from __future__ import annotations

import argparse
import base64
import json
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from windows7_receipt import sha256, verify_receipt

GUEST_RECEIPT = r"C:\hermes-win7-acceptance\receipt.json"
GUEST_LOGS = r"C:\hermes-win7-logs.zip"
CMD = r"C:\Windows\System32\cmd.exe"
TASKS = r"C:\Windows\System32\schtasks.exe"
SCRIPTS = Path(__file__).resolve().parent
BOOT_TIMEOUT = 180
TEST_TIMEOUT = 1500


def guest_command(connection: socket.socket, request: str, **arguments: object) -> object:
    message = json.dumps({"execute": request, "arguments": arguments}).encode() + b"\n"
    connection.sendall(message)
    # Keep one byte-oriented reader per request. No commands are pipelined.
    with connection.makefile("rb") as channel:
        reply = json.loads(channel.readline(1 << 20))
    if "error" in reply:
        raise RuntimeError(f"guest agent {request}: {reply['error']['desc']}")
    return reply["return"]


def sync_guest(connection: socket.socket) -> None:
    # QGA can retain partial requests and stale replies across reconnects.
    nonce = secrets.randbits(53)
    message = json.dumps({"execute": "guest-sync-delimited", "arguments": {"id": nonce}})
    connection.sendall(b"\xff" + message.encode() + b"\n")
    with connection.makefile("rb") as channel:
        for _ in range(32):
            line = channel.readline(1 << 20)
            if not line:
                break
            _, marker, payload = line.rpartition(b"\xff")
            if marker and json.loads(payload).get("return") == nonce:
                return
    raise RuntimeError("could not synchronize with the guest agent")


def wait_for_guest(path: Path, process: subprocess.Popen) -> socket.socket:
    deadline = time.monotonic() + BOOT_TIMEOUT
    while time.monotonic() < deadline and process.poll() is None:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(5)
        try:
            connection.connect(str(path))
            sync_guest(connection)
        except (OSError, RuntimeError, ValueError):
            connection.close()
            time.sleep(1)
        else:
            return connection
    raise RuntimeError(f"Windows 7 guest agent did not become ready (QEMU exit: {process.poll()})")


def read_guest_file(connection: socket.socket, source: str, destination: Path) -> None:
    handle = guest_command(connection, "guest-file-open", path=source, mode="rb")
    try:
        with destination.open("wb") as output:
            remaining = 32 * 1024 * 1024
            while remaining > 0:
                chunk = guest_command(connection, "guest-file-read", handle=handle, count=128 * 1024)
                assert isinstance(chunk, dict)
                data = base64.b64decode(chunk.get("buf-b64", ""), validate=True)
                if len(data) > remaining or (not data and not chunk["eof"]):
                    raise ValueError(f"invalid data for guest log {source}")
                remaining -= output.write(data)
                if chunk["eof"]:
                    return
            raise ValueError(f"guest log exceeds size limit: {source}")
    finally:
        guest_command(connection, "guest-file-close", handle=handle)


def write_guest_file(connection: socket.socket, path: str, data: bytes) -> None:
    handle = guest_command(connection, "guest-file-open", path=path, mode="wb")
    try:
        result = guest_command(connection, "guest-file-write", handle=handle, **{
            "buf-b64": base64.b64encode(data).decode(),
        })
        assert isinstance(result, dict)
        if result["count"] != len(data):
            raise RuntimeError(f"incomplete guest script write: {path}")
    finally:
        guest_command(connection, "guest-file-close", handle=handle)


def guest_process(connection: socket.socket, path: str, arguments: list[str]) -> bytes:
    job = guest_command(connection, "guest-exec", path=path, arg=arguments, **{"capture-output": True})
    assert isinstance(job, dict)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status = guest_command(connection, "guest-exec-status", pid=job["pid"])
        assert isinstance(status, dict)
        if status["exited"]:
            output = base64.b64decode(status.get("out-data", ""))
            if status.get("exitcode") != 0:
                error = base64.b64decode(status.get("err-data", ""))
                message = (output + error).decode(errors="replace").strip()
                raise RuntimeError(f"guest process failed ({status.get('exitcode')}): {path}: {message}")
            return output
        time.sleep(0.25)
    raise TimeoutError(f"guest process timed out: {path}")


def run_guest_task(connection: socket.socket, logs: Path, command: str) -> int:
    # The Win7 guest agent can launch native commands, but its service session
    # cannot start Windows PowerShell 5.1. Task Scheduler supplies a working SYSTEM session.
    name = f"HermesWin7-{secrets.token_hex(8)}"
    stem = f"C:\\{name}"
    script, stdout, stderr, result = (f"{stem}.{ext}" for ext in ("cmd", "out", "err", "exit"))
    encoded = base64.b64encode(command.encode("utf-16le")).decode()
    batch = "\r\n".join((
        "@echo off",
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        f" -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {encoded} >{stdout} 2>{stderr}",
        f"echo %errorlevel% >{result}.tmp",
        f"move /y {result}.tmp {result} >nul",
        "",
    ))
    write_guest_file(connection, script, batch.encode("ascii"))
    guest_process(connection, TASKS, ["/create", "/tn", name, "/sc", "onstart", "/ru", "system",
                                      "/tr", f"{CMD} /d /c {script}"])
    guest_process(connection, TASKS, ["/run", "/tn", name])
    deadline = time.monotonic() + TEST_TIMEOUT
    while time.monotonic() < deadline:
        output = guest_process(connection, CMD, ["/d", "/c", f"if exist {result} type {result}"])
        if output.strip():
            read_guest_file(connection, stdout, logs / "out-data.txt")
            read_guest_file(connection, stderr, logs / "err-data.txt")
            return int(output.strip())
        time.sleep(2)
    raise TimeoutError("Windows 7 compatibility test timed out")


def run_guest_case(connection: socket.socket, logs: Path, mode: str, evidence: dict[str, str]) -> None:
    command = r'''
$ErrorActionPreference = "Stop"
$disc = @(Get-WmiObject Win32_LogicalDisk -Filter "VolumeName='HERMES_WIN7'")
if ($disc.Count -ne 1) { throw "Windows 7 test ISO is missing" }
& (Join-Path ($disc[0].DeviceID + '\') 'windows7_guest_entry.ps1')
exit $LASTEXITCODE
'''
    exitcode = run_guest_task(connection, logs, command)
    read_guest_file(connection, GUEST_LOGS, logs / "guest-logs.zip")
    if exitcode != 0:
        raise RuntimeError(f"Windows 7 compatibility run failed ({exitcode})")
    receipt = logs / "receipt.json"
    read_guest_file(connection, GUEST_RECEIPT, receipt)
    verify_receipt(receipt, mode, evidence)


def run(image: Path, image_hash: str, logs: Path, mode: str, inputs: dict[str, Path]) -> None:
    if mode == "candidate" and (inputs["archive"].suffix.lower() != ".zip" or inputs["setup"].name != "Hermes-Setup.exe"):
        raise ValueError("candidate mode requires a ZIP and Hermes-Setup.exe")
    if mode == "loader-fixture" and inputs["fixture"].suffix.lower() != ".exe":
        raise ValueError("loader fixture must be an executable")
    if sha256(image) != image_hash:
        raise ValueError("approved Windows 7 image SHA-256 does not match")
    image_info = subprocess.run(
        ["qemu-img", "info", "--output=json", str(image)], check=True, capture_output=True, timeout=30,
    )
    metadata = json.loads(image_info.stdout)
    if metadata["format"] != "qcow2" or metadata.get("backing-filename") or metadata.get("format-specific", {}).get("data", {}).get("data-file"):
        raise ValueError("approved guest image must be a standalone qcow2 file")
    logs.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="slim-win7-") as temp:
        work = Path(temp)
        iso = work / "iso"
        iso.mkdir()
        manifest = {"mode": mode}
        evidence = {}
        for key, source in inputs.items():
            shutil.copyfile(source, iso / source.name)
            manifest[key] = source.name
            evidence[f"{key}_sha256"] = sha256(iso / source.name)
        manifest.update(evidence)
        if mode == "candidate":
            evidence["installed_archive_sha256"] = evidence["archive_sha256"]
        else:
            evidence["ntstatus"] = "0xC0000139"
        for name in ("windows7_guest_entry.ps1", "windows7_bundle_smoke.ps1"):
            shutil.copyfile(SCRIPTS / name, iso / name)
        (iso / "case.json").write_text(json.dumps(manifest), encoding="ascii")
        subprocess.run(["xorriso", "-as", "mkisofs", "-J", "-R", "-V", "HERMES_WIN7", "-o", "input.iso", "iso"],
                       cwd=work, check=True, timeout=180)
        subprocess.run(["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(image), "guest.qcow2"],
                       cwd=work, check=True, timeout=30)
        command = [
            "qemu-system-x86_64", "-machine", "pc,accel=kvm", "-m", "4096", "-smp", "2",
            "-drive", "file=guest.qcow2,format=qcow2,if=ide", "-cdrom", "input.iso", "-boot", "c",
            "-display", "none", "-monitor", "none", "-serial", "none", "-nic", "none", "-no-reboot",
            "-device", "virtio-serial", "-chardev", "socket,path=qga.sock,id=qga,server=on,wait=off",
            "-device", "virtserialport,chardev=qga,name=org.qemu.guest_agent.0",
        ]
        with (logs / "qemu.log").open("wb") as output:
            process = subprocess.Popen(command, cwd=work, stdout=output, stderr=subprocess.STDOUT)
            try:
                with wait_for_guest(work / "qga.sock", process) as connection:
                    run_guest_case(connection, logs, mode, evidence)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, type=Path)
    parser.add_argument("--image-sha256", required=True)
    parser.add_argument("--logs", required=True, type=Path)
    commands = parser.add_subparsers(dest="mode", required=True)
    candidate = commands.add_parser("candidate")
    candidate.add_argument("archive", type=Path)
    candidate.add_argument("setup", type=Path)
    commands.add_parser("loader-fixture").add_argument("fixture", type=Path)
    args = parser.parse_args()
    inputs = {"archive": args.archive, "setup": args.setup} if args.mode == "candidate" else {"fixture": args.fixture}
    run(args.image.resolve(), args.image_sha256.lower(), args.logs.resolve(), args.mode, inputs)


if __name__ == "__main__":
    main()
