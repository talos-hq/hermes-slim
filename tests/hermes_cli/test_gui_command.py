"""`hermes desktop` resolves, builds and launches the native app (`hermes-desktop`).

The fakes are real executables: the launch tests run one through ``cmd_gui`` and read back the
argv and environment it was started with, and the build tests run a stand-in ``soldr`` from PATH.
"""

from __future__ import annotations

import json
import os
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from hermes_cli import desktop_native, main_desktop
from hermes_cli.main import main as hermes_main

pytestmark = pytest.mark.platforms("posix")

_APP = """#!{python}
import json, os, sys
with open({record!r}, "w") as out:
    json.dump({{"argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd()}}, out)
sys.exit({code})
"""

_SOLDR = """#!{python}
import json, os, sys
with open({record!r}, "w") as out:
    json.dump({{"argv": sys.argv[1:], "cwd": os.getcwd()}}, out)
target = os.path.join(os.getcwd(), "target", "release")
os.makedirs(target, exist_ok=True)
binary = os.path.join(target, "hermes-desktop")
with open(binary, "w") as out:
    out.write("#!/bin/sh\\nexit 0\\n")
os.chmod(binary, 0o755)
"""


def _executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def _fake_app(path: Path, record: Path, code: int = 0) -> Path:
    return _executable(path, _APP.format(python=sys.executable, record=str(record), code=code))


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A checkout with the crate's sources, an empty PATH and no launcher-entry side effects."""
    root = tmp_path / "bundle" / "app"
    crate = root / "apps" / "desktop-native"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text("[package]\nname = 'hermes-desktop'\n")
    (crate / "src" / "main.rs").write_text("fn main() {}\n")
    tools = tmp_path / "path"
    tools.mkdir()
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("DESKTOP_STARTUP_ID", "test")  # an app-grid launch writes no launcher entry
    for name in (main_desktop.HERMES_ENV, main_desktop.PYTHON_ENV, main_desktop.CWD_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(main_desktop, "get_project_root", lambda: root)
    return root


def _args(**overrides) -> Namespace:
    return Namespace(**{"skip_build": False, "force_build": False, "build_only": False, "cwd": None, **overrides})


def _built(root: Path, record: Path, code: int = 0) -> Path:
    return _fake_app(desktop_native.built_binary_path(root), record, code)


def _soldr(tmp_path: Path) -> Path:
    record = tmp_path / "soldr.json"
    _executable(tmp_path / "path" / "soldr", _SOLDR.format(python=sys.executable, record=str(record)))
    return record


def _launch(args: Namespace) -> int:
    with pytest.raises(SystemExit) as exit_info:
        main_desktop.cmd_gui(args)
    return exit_info.value.code


def test_skip_build_launches_the_built_binary_with_the_backend_environment(checkout, tmp_path):
    record = tmp_path / "launch.json"
    binary = _built(checkout, record, code=7)
    project = tmp_path / "project"
    project.mkdir()

    assert _launch(_args(skip_build=True, cwd=str(project))) == 7

    launched = json.loads(record.read_text())
    assert launched["argv"] == []
    assert launched["env"][main_desktop.PYTHON_ENV] == sys.executable
    assert launched["env"][main_desktop.CWD_ENV] == str(project.resolve())
    assert binary.is_file()


def test_an_inherited_backend_environment_is_passed_through(checkout, tmp_path, monkeypatch):
    record = tmp_path / "launch.json"
    _built(checkout, record)
    monkeypatch.setenv(main_desktop.HERMES_ENV, "/bundle/bin/hermes")
    monkeypatch.setenv(main_desktop.PYTHON_ENV, "/bundle/python/bin/python3")

    assert _launch(_args(skip_build=True)) == 0

    env = json.loads(record.read_text())["env"]
    assert env[main_desktop.HERMES_ENV] == "/bundle/bin/hermes"
    assert env[main_desktop.PYTHON_ENV] == "/bundle/python/bin/python3"
    assert env[main_desktop.CWD_ENV] == os.getcwd()


def test_an_explicit_profile_flag_reaches_the_app(checkout, tmp_path, monkeypatch):
    record = tmp_path / "launch.json"
    _built(checkout, record)
    monkeypatch.setattr("hermes_cli.main.explicit_cli_profile", lambda: "work")

    assert _launch(_args(skip_build=True)) == 0

    assert json.loads(record.read_text())["argv"] == ["--profile", "work"]


def test_a_prebuilt_binary_beside_the_bundle_launcher_wins_over_the_checkout_build(checkout, tmp_path):
    built_record, prebuilt_record = tmp_path / "built.json", tmp_path / "prebuilt.json"
    _built(checkout, built_record)
    bundle = checkout.parent
    _executable(bundle / "bin" / "hermes", "#!/bin/sh\n")
    _fake_app(bundle / "bin" / "hermes-desktop", prebuilt_record)

    assert _launch(_args()) == 0

    assert prebuilt_record.is_file() and not built_record.exists()


def test_a_binary_in_a_parent_bin_without_a_hermes_launcher_is_not_a_prebuilt(checkout, tmp_path):
    _fake_app(checkout.parent / "bin" / "hermes-desktop", tmp_path / "stray.json")

    assert desktop_native.prebuilt_binary(checkout) is None


def test_a_missing_binary_is_built_with_soldr_in_the_crate_then_launched(checkout, tmp_path):
    soldr = _soldr(tmp_path)

    assert _launch(_args()) == 0

    build = json.loads(soldr.read_text())
    assert build["argv"] == ["cargo", "build", "--release", "--locked"]
    assert Path(build["cwd"]) == desktop_native.crate_dir(checkout)


def test_a_fresh_build_is_reused_and_a_stale_one_is_rebuilt(checkout, tmp_path):
    soldr = _soldr(tmp_path)
    binary = _built(checkout, tmp_path / "launch.json")
    source = desktop_native.crate_dir(checkout) / "src" / "main.rs"

    os.utime(source, (binary.stat().st_mtime - 60,) * 2)
    os.utime(desktop_native.crate_dir(checkout) / "Cargo.toml", (binary.stat().st_mtime - 60,) * 2)
    main_desktop.cmd_gui(_args(build_only=True))
    assert not soldr.exists()

    os.utime(source, (binary.stat().st_mtime + 60,) * 2)
    main_desktop.cmd_gui(_args(build_only=True))
    assert soldr.is_file()


def test_build_only_does_not_launch(checkout, tmp_path, capsys):
    record = tmp_path / "launch.json"
    binary = _built(checkout, record)

    main_desktop.cmd_gui(_args(build_only=True, skip_build=True))

    assert not record.exists()
    assert str(binary) in capsys.readouterr().out


def test_force_build_rebuilds_a_current_binary(checkout, tmp_path):
    soldr = _soldr(tmp_path)
    _built(checkout, tmp_path / "launch.json")

    main_desktop.cmd_gui(_args(build_only=True, force_build=True))

    assert soldr.is_file()


def test_without_a_binary_or_soldr_the_command_says_how_to_get_the_app(checkout, capsys):
    assert _launch(_args()) == 1

    assert "soldr cargo build --release --locked" in capsys.readouterr().out


def test_skip_build_without_a_binary_fails_instead_of_building(checkout, tmp_path, capsys):
    soldr = _soldr(tmp_path)

    assert _launch(_args(skip_build=True)) == 1

    assert not soldr.exists()
    assert "--skip-build" in capsys.readouterr().out


def test_a_stale_binary_still_launches_on_a_host_without_soldr(checkout, tmp_path, capsys):
    record = tmp_path / "launch.json"
    binary = _built(checkout, record)
    source = desktop_native.crate_dir(checkout) / "src" / "main.rs"
    os.utime(source, (binary.stat().st_mtime + 60,) * 2)

    assert _launch(_args()) == 0

    assert record.is_file()
    assert "older than its sources" in capsys.readouterr().out


def test_a_failed_build_exits_without_launching(checkout, tmp_path, capsys):
    _executable(tmp_path / "path" / "soldr", f"#!{sys.executable}\nimport sys\nsys.exit(3)\n")

    assert _launch(_args()) == 1

    assert "Desktop build failed" in capsys.readouterr().out


@pytest.mark.parametrize("alias", ["desktop", "gui"])
def test_both_command_names_parse_the_same_flags(alias, checkout, tmp_path, monkeypatch):
    record = tmp_path / "launch.json"
    _built(checkout, record)
    monkeypatch.setattr(sys, "argv", ["hermes", alias, "--skip-build", "--cwd", str(tmp_path)])

    with pytest.raises(SystemExit) as exit_info:
        hermes_main()

    assert exit_info.value.code == 0
    assert json.loads(record.read_text())["env"][main_desktop.CWD_ENV] == str(tmp_path.resolve())


def test_skip_build_and_force_build_cannot_be_combined(checkout, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["hermes", "desktop", "--skip-build", "--force-build"])

    with pytest.raises(SystemExit) as exit_info:
        hermes_main()

    assert exit_info.value.code == 2
    assert "not allowed with" in capsys.readouterr().err
