"""Windows 7 candidates select two hash-bound inputs and package separately."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from build_bundle import package
from win7_candidate import RECEIPT, load_inputs, select_pydantic_wheel, select_wheels, write_manifest


class Win7CandidateTests(unittest.TestCase):
    def test_bound_inputs_override_the_locked_wheel_and_label_the_zip(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            lock = root / "uv.lock"
            lock.write_text('[[package]]\nname = "pydantic-core"\nversion = "2.50.1"\n')
            artifacts = {}
            for key, name in (
                ("runtime", "python.3.14.9.nupkg"),
                ("pydantic_core", "pydantic_core-2.50.1-cp314-cp314-win_amd64.whl"),
            ):
                (root / name).write_bytes(key.encode())
                artifacts[key] = {"path": name, "sha256": hashlib.sha256(key.encode()).hexdigest()}
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(artifacts))

            paths, digests = load_inputs(manifest, "3.14.9", lock)
            requirements = root / "requirements.txt"
            requirements.write_text("pydantic-core==2.50.1 ; python_full_version >= '3.14'\nhttpx==0.28.1\n")
            select_pydantic_wheel(requirements, paths["pydantic_core"])
            self.assertEqual(requirements.read_text(), f'pydantic-core @ {paths["pydantic_core"].as_uri()}\nhttpx==0.28.1\n')
            bundle = root / "hermes-slim"
            bundle.mkdir()
            (bundle / RECEIPT).write_text(json.dumps(digests))
            archive = package("win32-x64", root / "out", root, root)
            self.assertTrue(archive.name.endswith("-win32-x64-win7-candidate.zip"))
            self.assertTrue(archive.with_suffix(".zip.sha256").is_file())
            with ZipFile(archive) as candidate:
                self.assertEqual(json.loads(candidate.read(f"hermes-slim/{RECEIPT}")), digests)
            paths["runtime"].write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                load_inputs(manifest, "3.14.9", lock)

    def test_write_manifest_and_select_multiple_rebuilt_wheels(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            lock = root / "uv.lock"
            lock.write_text(
                '[[package]]\nname = "pydantic-core"\nversion = "2.50.1"\n'
                '[[package]]\nname = "jiter"\nversion = "0.17.0"\n'
                '[[package]]\nname = "primp"\nversion = "2.0.1"\n',
                encoding="utf-8",
            )
            runtime = root / "python.3.14.9.nupkg"
            runtime.write_bytes(b"runtime-bytes")
            runtime.with_name(runtime.name + ".sha256").write_text(
                f"{hashlib.sha256(b'runtime-bytes').hexdigest()}  {runtime.name}\n",
                encoding="utf-8",
            )
            wheels_dir = root / "wheels"
            wheels_dir.mkdir()
            for fname, data in (
                ("pydantic_core-2.50.1-cp314-cp314-win_amd64.whl", b"pc"),
                ("jiter-0.17.0-cp314-cp314-win_amd64.whl", b"jt"),
                ("primp-2.0.1-cp310-abi3-win_amd64.whl", b"pr"),
            ):
                whl = wheels_dir / fname
                whl.write_bytes(data)
                whl.with_name(fname + ".sha256").write_text(
                    f"{hashlib.sha256(data).hexdigest()}  {fname}\n",
                    encoding="utf-8",
                )

            manifest = root / "manifest.json"
            written = write_manifest(runtime, wheels_dir, manifest, lock)
            self.assertEqual(set(written), {"runtime", "pydantic_core", "jiter", "primp"})

            paths, digests = load_inputs(manifest, "3.14.9", lock)
            self.assertEqual(set(paths), {"runtime", "pydantic_core", "jiter", "primp"})
            self.assertEqual(len(digests), 4)

            reqs = root / "requirements.txt"
            reqs.write_text(
                "pydantic-core==2.50.1 ; python_full_version >= '3.14'\n"
                "jiter==0.17.0 ; python_full_version >= '3.14'\n"
                "primp==2.0.1 ; python_full_version >= '3.14'\n"
                "httpx==0.28.1\n",
                encoding="utf-8",
            )
            select_wheels(reqs, {k: v for k, v in paths.items() if k != "runtime"})
            rendered = reqs.read_text(encoding="utf-8")
            self.assertIn(f"pydantic-core @ {paths['pydantic_core'].as_uri()}\n", rendered)
            self.assertIn(f"jiter @ {paths['jiter'].as_uri()}\n", rendered)
            self.assertIn(f"primp @ {paths['primp'].as_uri()}\n", rendered)
            self.assertIn("httpx==0.28.1\n", rendered)
