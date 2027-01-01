"""An empty ``openrouter:`` key loads as None and must mean "no settings", like a missing section."""

import hermes_cli.config
from agent import auxiliary_client


def test_empty_openrouter_section_builds_the_same_headers_as_a_missing_one(monkeypatch):
    monkeypatch.delenv("HERMES_OPENROUTER_CACHE", raising=False)
    monkeypatch.setattr(hermes_cli.config, "load_config_readonly", dict)
    missing = auxiliary_client.build_or_headers()
    monkeypatch.setattr(hermes_cli.config, "load_config_readonly", lambda: {"openrouter": None})
    assert auxiliary_client.build_or_headers() == missing
