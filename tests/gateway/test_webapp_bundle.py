"""A Webapp whose bundle is missing or out of date is reported unavailable, and says what to use.

The gateway serves the Webapp from a built bundle. Hermes no longer builds that bundle, so until it
has its ``index.html`` the gateway reports the Webapp unavailable, names ``hermes desktop`` and
``hermes dashboard`` instead of a build command, mints no launch link and answers ``/`` with the same
reason. The listener picks a bundle up as soon as one is in place, without a restart. A bundle an
earlier release marked out of date is refused the same way until it is replaced. The live cases run
a real gateway listener in a child process (``fixtures/webapp_fallback_peer.py``).
"""
import pytest

from gateway import webapp_listener
from hermes_cli import webapp_launcher as launcher
from tests.gateway.fixtures.webapp_fallback_peer import free_port, run


@pytest.fixture(scope="module")
def unbuilt(tmp_path_factory):
    return run(tmp_path_factory.mktemp("unbuilt"), {"webapp": {"enabled": True, "port": free_port()},
                                                    "built": False})


def test_an_unbuilt_webapp_is_unavailable_and_names_the_alternatives(unbuilt):
    assert unbuilt["start_error"] is None, unbuilt.get("start_traceback")
    status = unbuilt["status"]
    assert (status["state"], status["url"]) == ("unavailable", None)
    assert "hermes desktop" in status["reason"] and "index.html" in status["reason"]


def test_an_unbuilt_webapp_mints_no_launch_link(unbuilt):
    assert webapp_listener.NOT_BUILT in unbuilt["launch"]["refused"]


def test_an_unbuilt_webapp_page_offers_no_build_command(unbuilt):
    assert unbuilt["index"]["status"] == 404
    assert "hermes desktop" in unbuilt["index"]["body"]
    assert "run build" not in unbuilt["index"]["body"]


def test_the_webapp_is_served_once_built_without_a_restart(unbuilt):
    assert unbuilt["status_once_built"]["state"] == "serving"
    assert unbuilt["index_once_built"] == {"status": 200, "is_webapp": True}


@pytest.fixture(scope="module")
def stale(tmp_path_factory):
    return run(tmp_path_factory.mktemp("stale"), {"webapp": {"enabled": True, "port": free_port()},
                                                  "stale": True})


def test_a_bundle_marked_out_of_date_is_unavailable_and_is_not_served(stale):
    """An earlier release's ``hermes update`` marked a bundle it could not rebuild. The gateway
    reports the Webapp unavailable rather than serving that bundle as current: no launch link, and
    ``/`` answers with the reason instead of the old page."""
    assert stale["start_error"] is None, stale.get("start_traceback")
    status = stale["status"]
    assert (status["state"], status["url"]) == ("unavailable", None)
    assert status["reason"] == webapp_listener.NOT_REBUILT
    assert webapp_listener.NOT_BUILT in stale["launch"]["refused"]
    assert stale["index"]["status"] == 503
    assert "hermes desktop" in stale["index"]["body"]
    assert "WEBAPP_BUNDLE" not in stale["index"]["body"]


def test_a_replaced_bundle_is_served_without_a_restart(stale):
    assert stale["status_once_built"]["state"] == "serving"
    assert stale["index_once_built"] == {"status": 200, "is_webapp": True}


def test_the_launcher_reports_an_unbuilt_webapp_without_asking_for_a_restart(monkeypatch, tmp_path, capsys):
    # Building it is enough: the running gateway serves the bundle once it exists.
    reason = webapp_listener.bundle_missing_reason(tmp_path / "dist-webapp")
    answer = {"ok": True, "result": {"state": "unavailable", "url": None, "reason": reason}}
    monkeypatch.setattr(launcher, "_control", lambda home, verb, params=None: answer)
    assert launcher._status(tmp_path) == 0
    out = capsys.readouterr().out
    assert reason in out
    assert launcher.RESTART_COMMAND not in out


def test_a_built_webapp_has_no_missing_bundle_reason(tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    assert webapp_listener.bundle_missing_reason(tmp_path) is None
