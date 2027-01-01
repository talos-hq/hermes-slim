"""pyrighter's ``--outputjson`` and settings, parsed once into typed values for the lint gate."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class Severity(Enum):
    """The report's severities; only MAJOR blocks."""

    MAJOR = "major"
    MINOR = "minor"
    INFO = "info"


_SEVERITIES = {"error": Severity.MAJOR, "warning": Severity.MINOR, "information": Severity.INFO}


@dataclass(frozen=True)
class Finding:
    """One diagnostic, its path relative to the checked tree and its line 1-based."""

    rule: str
    severity: Severity
    path: str
    line: int
    message: str


def parse_pin(pyproject: str) -> str | None:
    """The version in ``[tool.hermes-lint] pyrighter``, or None."""
    pin = tomllib.loads(pyproject).get("tool", {}).get("hermes-lint", {}).get("pyrighter")
    return pin if isinstance(pin, str) else None


def parse_settings_json(pyproject: str) -> str | None:
    """``[tool.pyrighter]`` as ``pyrightconfig.json`` text, or None when the file has no such table."""
    settings = tomllib.loads(pyproject).get("tool", {}).get("pyrighter")
    return None if settings is None else json.dumps(settings)


def parse_findings(raw: str, root: Path) -> list[Finding]:
    """The diagnostics of one run in ``root``; RuntimeError unless the run really checked something."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"pyrighter emitted invalid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("generalDiagnostics"), list):
        raise RuntimeError("pyrighter JSON output has no generalDiagnostics list")
    if not data.get("summary", {}).get("filesAnalyzed"):
        raise RuntimeError("pyrighter analyzed no files")
    resolved_root = root.resolve()
    findings: list[Finding] = []
    for item in data["generalDiagnostics"]:
        path = Path(item["file"])
        if path.is_relative_to(resolved_root):
            path = path.relative_to(resolved_root)
        findings.append(Finding(
            rule=item.get("rule") or "syntax-error", severity=_SEVERITIES.get(item["severity"], Severity.MAJOR),
            path=path.as_posix(), line=item["range"]["start"]["line"] + 1, message=" ".join(item["message"].split())))
    return findings


def render_report(findings: list[Finding]) -> str:
    """The report format ``scripts/lint_diff.py`` reads."""
    return json.dumps([{
        "check_name": f.rule, "severity": f.severity.value, "description": f.message,
        "location": {"path": f.path, "positions": {"begin": {"line": f.line}}},
    } for f in findings])


def parse_is_report(raw: str) -> bool:
    """Whether ``raw`` is a stored report; JSONDecodeError when it is not JSON at all."""
    return isinstance(json.loads(raw), list)
