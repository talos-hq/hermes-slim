"""Enforce zero raw environment access outside slim/_env.py and sync with slim/env.json.

    python -m unittest slim/tests/test_env_hygiene.py -v
"""

from __future__ import annotations

import ast
import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
SLIM = REPO / "slim"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from slim import _env
from slim._env import EnvKey


def _prod_slim_py_files() -> list[Path]:
    return sorted(
        p
        for p in SLIM.rglob("*.py")
        if "tests" not in p.parts
        and "__pycache__" not in p.parts
        and p.resolve() != (SLIM / "_env.py").resolve()
    )


class EnvHygieneTests(unittest.TestCase):
    def test_zero_raw_os_env_calls_outside_adapter(self):
        offenders: list[str] = []
        for path in _prod_slim_py_files():
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            rel = path.relative_to(REPO).as_posix()
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "os"
                    and node.attr in ("environ", "getenv", "putenv", "unsetenv")
                ):
                    offenders.append(f"{rel}:{node.lineno}: os.{node.attr}")
                if isinstance(node, ast.ImportFrom) and node.module == "os":
                    for alias in node.names:
                        if alias.name in ("environ", "getenv", "putenv", "unsetenv"):
                            offenders.append(f"{rel}:{node.lineno}: from os import {alias.name}")
        self.assertEqual(offenders, [], "raw os env access outside slim/_env.py:\n" + "\n".join(offenders))

    def test_zero_raw_subprocess_env_kwargs_outside_adapter(self):
        offenders: list[str] = []
        for path in _prod_slim_py_files():
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            rel = path.relative_to(REPO).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "env":
                            offenders.append(f"{rel}:{node.lineno}: env= keyword argument")
        self.assertEqual(offenders, [], "raw env= kwargs outside slim/_env.py:\n" + "\n".join(offenders))

    def test_env_json_matches_env_key_enum(self):
        manifest = json.loads((SLIM / "env.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("schema_version"), 1)
        keys = manifest.get("keys")
        self.assertIsInstance(keys, list)
        json_names = [entry["name"] for entry in keys]
        self.assertEqual(json_names, sorted(json_names), "slim/env.json keys must be sorted by name")
        self.assertEqual(len(json_names), len(set(json_names)), "duplicate key names in slim/env.json")

        enum_names = sorted(member.value for member in EnvKey)
        self.assertEqual(json_names, enum_names, "slim/env.json and slim/_env.py EnvKey drifted")

    def test_canonical_flag_and_child_env_behavior(self):
        for truthy in ("1", "true", "TRUE", " yes ", "On"):
            self.assertTrue(_env.flag_value(truthy), truthy)
        for falsy in ("", "0", "false", "no", "off", "maybe", "2"):
            self.assertFalse(_env.flag_value(falsy), falsy)
        self.assertTrue(_env.is_off_value("false"))
        self.assertTrue(_env.is_off_value(" 0 "))
        self.assertFalse(_env.is_off_value(""))
        self.assertTrue(_env.foreign_flag_value("custom"))
        self.assertFalse(_env.foreign_flag_value("off"))

        self.assertTrue(_env.flag(EnvKey.USE_DELL_LINUX, {"USE_DELL_LINUX": "yes"}))
        self.assertFalse(_env.flag(EnvKey.USE_DELL_LINUX, {"USE_DELL_LINUX": "false"}))
        self.assertFalse(_env.flag(EnvKey.USE_DELL_LINUX, {}))

        child = _env.child_env(
            {"NPM_CONFIG_REGISTRY": "http://bad.local/npm", "KEEP": "1", "PYTHONPATH": "/old"},
            remove=(EnvKey.PYTHONPATH,),
            remove_case_insensitive=(EnvKey.NPM_CONFIG_REGISTRY,),
            values={EnvKey.NPM_CONFIG_REGISTRY: "https://registry.npmjs.org/"},
        )
        self.assertEqual(child.get_key(EnvKey.NPM_CONFIG_REGISTRY), "https://registry.npmjs.org/")
        self.assertNotIn("NPM_CONFIG_REGISTRY", child)
        self.assertNotIn("PYTHONPATH", child)
        self.assertEqual(child["KEEP"], "1")


if __name__ == "__main__":
    unittest.main()
