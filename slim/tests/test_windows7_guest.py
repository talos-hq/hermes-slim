"""Transport and receipt checks can be exercised before a guest is provisioned."""

import base64
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from windows7_guest import CMD, GUEST_LOGS, GUEST_RECEIPT, TASKS, guest_command, run_guest_case, sync_guest


class Windows7GuestTests(unittest.TestCase):
    def test_agent_command_round_trip(self):
        client, peer = socket.socketpair()
        with client, peer:
            client.settimeout(1)
            peer.settimeout(1)
            peer.sendall(b'{"return":{"pid":8}}\n')
            self.assertEqual(guest_command(client, "guest-exec", path="fixture.exe"), {"pid": 8})
            self.assertEqual(json.loads(peer.recv(1024)), {
                "execute": "guest-exec", "arguments": {"path": "fixture.exe"},
            })

    def test_reconnect_resynchronizes_after_stale_responses(self):
        client, peer = socket.socketpair()
        with client, peer, patch("windows7_guest.secrets.randbits", return_value=42):
            client.settimeout(1)
            peer.settimeout(1)
            peer.sendall(b'{"return":42}\n{"partial"\xff{"return":42}\n')
            sync_guest(client)
            command = peer.recv(1024)
            self.assertTrue(command.startswith(b"\xff"))
            self.assertEqual(json.loads(command[1:]), {"execute": "guest-sync-delimited", "arguments": {"id": 42}})

    def test_successful_guest_retrieves_logs_and_checks_receipt(self):
        archive = b"logs"
        receipt = json.dumps({
            "schema": 1, "os_version": "6.1.7601", "service_pack": 1, "architecture": "AMD64",
            "mode": "loader-fixture", "evidence": {"fixture_sha256": "0" * 64, "ntstatus": "0xC0000139"},
        }).encode()
        replies = [
            3, {"buf-b64": "", "eof": True}, {},
            4, {"buf-b64": "", "eof": True}, {},
            1, {"buf-b64": base64.b64encode(archive).decode(), "eof": True}, {},
            2, {"buf-b64": base64.b64encode(receipt).decode(), "eof": True}, {},
        ]
        with (
            tempfile.TemporaryDirectory() as temp,
            patch("windows7_guest.guest_command", side_effect=replies) as agent,
            patch("windows7_guest.guest_process", side_effect=[b"", b"", b"0\r\n"]) as process,
            patch("windows7_guest.write_guest_file") as write,
        ):
            logs = Path(temp)
            run_guest_case(None, logs, "loader-fixture", {"fixture_sha256": "0" * 64, "ntstatus": "0xC0000139"})
            script = write.call_args.args[1]
            batch = write.call_args.args[2]
            name = script.removeprefix("C:\\").removesuffix(".cmd")
            self.assertIn(b"-NonInteractive -ExecutionPolicy Bypass -EncodedCommand", batch)
            self.assertEqual(process.call_args_list, [
                call(None, TASKS, ["/create", "/tn", name, "/sc", "onstart", "/ru", "system",
                                   "/tr", f"{CMD} /d /c {script}"]),
                call(None, TASKS, ["/run", "/tn", name]),
                call(None, CMD, ["/d", "/c", f"if exist C:\\{name}.exit type C:\\{name}.exit"]),
            ])
            self.assertIn(call(None, "guest-file-open", path=GUEST_LOGS, mode="rb"), agent.call_args_list)
            self.assertIn(call(None, "guest-file-open", path=GUEST_RECEIPT, mode="rb"), agent.call_args_list)
            self.assertEqual((logs / "guest-logs.zip").read_bytes(), archive)
            self.assertEqual((logs / "receipt.json").read_bytes(), receipt)
