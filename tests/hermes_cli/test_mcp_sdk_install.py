"""MCP CLI surfaces missing optional MCP SDK status cleanly (#87)."""

import pytest


@pytest.mark.parametrize("missing", [True, False])
def test_list_sdk_status(monkeypatch, capsys, missing):
    from hermes_cli import mcp_config

    monkeypatch.setattr(
        mcp_config, "_get_mcp_servers", lambda: {"demo": {"command": "demo"}}
    )
    monkeypatch.setattr(
        "importlib.util.find_spec", lambda name: None if missing else object()
    )
    monkeypatch.setattr("pm.features.read_features", list)
    mcp_config.cmd_mcp_list()
    output = capsys.readouterr().out
    if missing:
        assert "⚠ SDK missing" in output
        assert "hermes pm install --extra mcp" in output
        assert "✓ enabled" not in output
    else:
        assert "✓ enabled" in output
        assert "SDK missing" not in output
