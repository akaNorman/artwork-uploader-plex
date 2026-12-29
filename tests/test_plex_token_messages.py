"""A failed Plex connection names the setting to check and shows no part of the Plex token."""

import copy
import json
import runpy
import sys
from pathlib import Path

import plexapi.exceptions
import pytest
import requests

import core.globals as app_globals
import web_routes
from core.exceptions import PlexConnectorException
from plex.plex_connector import PlexConnector
from services.utility_service import UtilityService

REPO_ROOT = Path(__file__).resolve().parent.parent

# Letters that no message holds in this order, so a short run of them can only be the token
PLEX_TOKEN = "-".join(["zqxj", "vkwq", "jxzk"])


def token_fragments_in(text):
    """Every run of three characters of the token that the text shows."""
    fragments = [PLEX_TOKEN[i:i + 3] for i in range(len(PLEX_TOKEN) - 2)]
    return [fragment for fragment in fragments if fragment in text]


@pytest.fixture
def plex_refuses_the_token(monkeypatch):
    def refuse(base_url, token, timeout=None):
        raise plexapi.exceptions.Unauthorized(f"(401) unauthorized; {base_url}/")

    monkeypatch.setattr("plex.plex_connector.PlexServer", refuse)


@pytest.mark.unit
def test_a_refused_token_is_not_in_the_connection_error(plex_refuses_the_token):
    connector = PlexConnector("http://plex.example:32400", PLEX_TOKEN)

    with pytest.raises(PlexConnectorException) as refused:
        connector.connect()

    assert token_fragments_in(str(refused.value)) == []
    assert "Invalid Plex token" in str(refused.value)
    assert '"token" in config.json' in str(refused.value)


@pytest.mark.unit
def test_saving_a_token_plex_refuses_keeps_it_out_of_the_status_line(web_harness, plex_refuses_the_token, monkeypatch):
    web_harness.config.base_url = "http://plex.example:32400"
    web_harness.config.token = ""
    web_harness.config.plex_connect_timeout = 10
    monkeypatch.setattr(type(web_harness.config), "save", lambda self: None, raising=False)
    monkeypatch.setattr(web_routes, "Config", lambda: copy.deepcopy(web_harness.config))
    monkeypatch.setattr(app_globals, "plex", PlexConnector())
    client = web_harness.socket_client()

    client.emit("save_config", {"instance_id": "abc", "config": {"auth_password": "", "token": PLEX_TOKEN}})

    statuses = [
        message["args"][0]["message"] for message in client.get_received() if message["name"] == "status_update"
    ]
    assert token_fragments_in("\n".join(statuses)) == []
    assert ['"token" in config.json' in status for status in statuses] == [True]


@pytest.fixture
def run_bulk_from_the_command_line(tmp_path, monkeypatch, capsys):
    """Start the real script on a config of its own, and return what it printed before it exited."""
    # The script fills core.globals as it starts, so each value goes back afterwards
    for name, value in list(vars(app_globals).items()):
        if not name.startswith("__"):
            monkeypatch.setattr(app_globals, name, value)
    monkeypatch.setattr(UtilityService, "get_exe_dir", staticmethod(lambda: str(tmp_path)))
    monkeypatch.setattr(sys, "argv", ["artwork_curator.py", "bulk"])
    monkeypatch.chdir(tmp_path)

    def run(token):
        (tmp_path / "config").mkdir()
        settings = {"base_url": "http://plex.example:32400", "token": token, "tv_library": ["TV Shows"]}
        (tmp_path / "config" / "config.json").write_text(json.dumps(settings), encoding="utf-8")
        with pytest.raises(SystemExit) as stopped:
            runpy.run_path(str(REPO_ROOT / "artwork_curator.py"), run_name="__main__")
        assert stopped.value.code == 1
        return capsys.readouterr().out

    return run


@pytest.mark.unit
@pytest.mark.parametrize("failure, reason", [
    (plexapi.exceptions.Unauthorized("(401) unauthorized"), "Invalid Plex token"),
    (requests.exceptions.ConnectTimeout("timed out"), "timed out after"),
    (requests.exceptions.ConnectionError("refused"), "Unable to connect to Plex server"),
], ids=["refused-token", "timeout", "unreachable"])
def test_a_command_line_run_that_cannot_connect_prints_no_part_of_the_token(
    run_bulk_from_the_command_line, monkeypatch, failure, reason
):
    def fail(base_url, token, timeout=None):
        raise failure

    monkeypatch.setattr("plex.plex_connector.PlexServer", fail)

    printed = run_bulk_from_the_command_line(PLEX_TOKEN)

    assert reason in printed
    assert token_fragments_in(printed) == []
    assert "- token: (set)" in printed


@pytest.mark.unit
def test_a_command_line_run_with_no_token_says_it_is_not_set(run_bulk_from_the_command_line):
    printed = run_bulk_from_the_command_line("")

    assert "- token: (not set)" in printed
