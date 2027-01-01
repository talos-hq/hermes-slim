"""build_bundle.fetch survives a runner's network dropping out."""

import hashlib
import io
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

from slim import build_bundle

URL = "https://example.invalid/tool.tar.gz"


class FetchTests(unittest.TestCase):
    def fetch(self, answers: list[object]) -> tuple[bytes, int]:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(build_bundle.time, "sleep"),
            mock.patch.object(build_bundle.urllib.request, "urlopen", side_effect=answers) as urlopen,
        ):
            path = build_bundle.fetch(URL, hashlib.sha256(b"tool").hexdigest(), Path(tmp))
            return path.read_bytes(), urlopen.call_count

    def test_retries_a_dns_failure(self):
        self.assertEqual(self.fetch([urllib.error.URLError("no DNS"), io.BytesIO(b"tool")]), (b"tool", 2))

    def test_does_not_retry_a_missing_file(self):
        missing = urllib.error.HTTPError(URL, 404, "Not Found", Message(), None)
        self.addCleanup(missing.close)
        with self.assertRaises(urllib.error.HTTPError):
            self.fetch([missing, io.BytesIO(b"tool")])


if __name__ == "__main__":
    unittest.main()
